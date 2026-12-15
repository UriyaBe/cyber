# --- ייבוא ספריות ---
import os           # קריאת משתני סביבה (הפורט וכתובת מסד הנתונים ש-Railway נותן)
import re           # בדיקת תבנית של שם משתמש
import json         # המרה בין טקסט JSON לנתונים של פייתון
import random       # יצירת מספר אקראי לשם האורח
import asyncio      # טיפול בכמה שחקנים במקביל
import websockets   # חיבור דו-כיווני בזמן אמת עם הדפדפן
import asyncpg      # ספרייה שמדברת עם מסד הנתונים PostgreSQL
import bcrypt       # הצפנת סיסמאות (hash) - לעולם לא שומרים סיסמה גלויה!

# כתובת מסד הנתונים. Railway מכניס אותה אוטומטית כמשתנה סביבה בשם DATABASE_URL
DATABASE_URL = os.environ.get("DATABASE_URL")

# "בריכת חיבורים" למסד הנתונים - נוצרת פעם אחת כשהשרת עולה
db_pool = None

# --- נתוני החדר ---
room = []            # רשימת השחקנים שנמצאים כרגע בחדר המשחק (עד 2)
game_reports = {}    # מי דיווח מי ניצח: {"white": "black", "black": "black"}

# --- כללי שם משתמש וסיסמה ---
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,16}$")   # 3-16 תווים: אותיות באנגלית, ספרות, קו תחתון
MAX_FAILED_ATTEMPTS = 5                                  # אחרי כמה ניסיונות כושלים מנתקים את החיבור


class Player:
    """אובייקט שמייצג שחקן מחובר: החיבור שלו, השם, והאם הוא אורח"""
    def __init__(self, ws):
        self.ws = ws
        self.authenticated = False   # האם כבר התחבר / נרשם / נכנס כאורח
        self.is_guest = False
        self.username = None
        self.user_id = None          # המספר של המשתמש בטבלת users (לאורח נשאר None)
        self.color = None            # "white" או "black" (רק כשהוא בחדר)


async def send(ws, data):
    """פונקציית עזר: שולחת מילון פייתון כ-JSON"""
    await ws.send(json.dumps(data))


# =====================================================================
#                          מסד נתונים
# =====================================================================

async def init_db():
    """מתחבר למסד הנתונים ויוצר את הטבלאות אם הן עדיין לא קיימות"""
    global db_pool
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set - add the PostgreSQL variable in Railway")
    db_pool = await asyncpg.create_pool(DATABASE_URL)

    # טבלה = כמו גיליון באקסל. כל שורה היא משתמש / משחק.
    await db_pool.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id            SERIAL PRIMARY KEY,
            username      TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    await db_pool.execute("""
        CREATE TABLE IF NOT EXISTS games (
            id        SERIAL PRIMARY KEY,
            white_id  INTEGER NOT NULL REFERENCES users(id),
            black_id  INTEGER NOT NULL REFERENCES users(id),
            winner_id INTEGER REFERENCES users(id),   -- ריק (NULL) = תיקו
            played_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    print("Database ready.")


async def register_user(username, password):
    """יוצר משתמש חדש. מחזיר את ה-id שלו, או None אם שם המשתמש כבר תפוס"""
    # bcrypt איטי בכוונה (זה מה שמגן מפני ניחושים), אז מריצים אותו ב-thread נפרד
    # כדי שהשרת לא ייתקע לשאר השחקנים
    pw_hash = await asyncio.to_thread(bcrypt.hashpw, password.encode("utf-8"), bcrypt.gensalt())
    try:
        # $1 ו-$2 הם "פרמטרים": הערכים נשלחים בנפרד מהשאילתה, וזה מה שמגן מ-SQL Injection
        return await db_pool.fetchval(
            "INSERT INTO users (username, password_hash) VALUES ($1, $2) RETURNING id",
            username, pw_hash.decode("utf-8"),
        )
    except asyncpg.UniqueViolationError:
        return None


async def check_login(username, password):
    """בודק שם משתמש וסיסמה. מחזיר את ה-id אם נכון, אחרת None"""
    row = await db_pool.fetchrow(
        "SELECT id, password_hash FROM users WHERE username = $1", username
    )
    if row is None:
        return None
    ok = await asyncio.to_thread(
        bcrypt.checkpw, password.encode("utf-8"), row["password_hash"].encode("utf-8")
    )
    return row["id"] if ok else None


async def save_game(white, black, winner):
    """שומר משחק שהסתיים. winner הוא "white" / "black" / "draw" """
    # אורחים לא נשמרים בכלל: אם אחד השחקנים אורח, לא שומרים את המשחק
    if white.is_guest or black.is_guest:
        return
    if winner == "draw":
        winner_id = None
    else:
        winner_id = white.user_id if winner == "white" else black.user_id
    await db_pool.execute(
        "INSERT INTO games (white_id, black_id, winner_id) VALUES ($1, $2, $3)",
        white.user_id, black.user_id, winner_id,
    )
    print(f"Game saved: {white.username} vs {black.username}, winner: {winner}")


# =====================================================================
#                      הרשמה / התחברות / אורח
# =====================================================================

async def handle_auth(player, data, failed):
    """מטפל בהודעת הרשמה / התחברות / אורח. מחזיר True אם הצליח"""
    msg_type = data.get("type")

    if msg_type == "guest":
        player.is_guest = True
        player.username = f"Guest_{random.randint(1000, 9999)}"
        player.authenticated = True
        await send(player.ws, {"type": "auth_ok", "username": player.username, "guest": True})
        return True

    if msg_type not in ("register", "login"):
        await send(player.ws, {"type": "auth_error", "message": "You must log in first."})
        return False

    username = data.get("username")
    password = data.get("password")

    # בדיקות תקינות - תמיד בשרת, כי אי אפשר לסמוך על מה שהדפדפן שולח
    if not isinstance(username, str) or not isinstance(password, str):
        await send(player.ws, {"type": "auth_error", "message": "Invalid request."})
        return False

    if msg_type == "register":
        if not USERNAME_PATTERN.match(username):
            await send(player.ws, {"type": "auth_error",
                "message": "Username must be 3-16 characters: English letters, digits or _"})
            return False
        # bcrypt מוגבל ל-72 בייטים של סיסמה
        if not (6 <= len(password.encode("utf-8")) <= 72):
            await send(player.ws, {"type": "auth_error",
                "message": "Password must be 6-72 characters."})
            return False
        user_id = await register_user(username, password)
        if user_id is None:
            await send(player.ws, {"type": "auth_error", "message": "Username already taken."})
            return False
    else:  # login
        user_id = await check_login(username, password)
        if user_id is None:
            await send(player.ws, {"type": "auth_error", "message": "Wrong username or password."})
            return False

    # שחקן שכבר מחובר בחשבון הזה (למשל משני טאבים) - לא מאפשרים
    if any(p.user_id == user_id for p in room):
        await send(player.ws, {"type": "auth_error", "message": "This user is already connected."})
        return False

    player.user_id = user_id
    player.username = username
    player.authenticated = True
    await send(player.ws, {"type": "auth_ok", "username": username, "guest": False})
    return True


# =====================================================================
#                          ניהול החדר והמשחק
# =====================================================================

def get_opponent(player):
    """מחזיר את היריב של השחקן, או None אם אין"""
    return next((p for p in room if p is not player), None)


async def join_room(player):
    """השחקן לחץ על 'play ONLINE'"""
    if player in room:
        return
    if len(room) >= 2:
        await send(player.ws, {"type": "error", "message": "Room is full. Game already started."})
        return

    # הצבע הוא מה שהיריב לא לקח (כך לא יוצא שני שחקנים באותו צבע)
    opponent = get_opponent(player)
    player.color = "black" if (opponent and opponent.color == "white") else "white"
    room.append(player)

    await send(player.ws, {"type": "init", "color": player.color})
    print(f"{player.username} joined as {player.color}")

    if len(room) == 2:
        print("Both players connected - Game starting!")
        game_reports.clear()
        for p in room:
            # שולחים גם את שם היריב, כדי שאפשר יהיה להציג אותו במסך
            other = get_opponent(p)
            await send(p.ws, {"type": "start", "opponent": other.username})


async def leave_room(player, notify=True):
    """מוציא שחקן מהחדר (יציאה ידנית או ניתוק)"""
    if player not in room:
        return
    opponent = get_opponent(player)
    room.remove(player)
    player.color = None
    game_reports.clear()
    if notify and opponent:
        try:
            await send(opponent.ws, {"type": "opponent_left"})
        except websockets.exceptions.ConnectionClosed:
            pass


async def handle_game_over(player, data):
    """שחקן מדווח על סיום משחק: {"type": "game_over", "winner": "white"/"black"/"draw"}"""
    if player not in room or len(room) < 2:
        return
    winner = data.get("winner")
    if winner not in ("white", "black", "draw"):
        return

    game_reports[player.color] = winner

    # ממתינים לדיווח משני השחקנים. נשמור רק אם שניהם מסכימים על התוצאה.
    # כך שחקן אחד לא יכול להכריז לבד "ניצחתי".
    if len(game_reports) < 2:
        return

    if game_reports["white"] == game_reports["black"]:
        white = next(p for p in room if p.color == "white")
        black = next(p for p in room if p.color == "black")
        await save_game(white, black, winner)
    else:
        print("Players disagree about the result - game not saved.")

    # המשחק נגמר: מנקים את החדר. כדי לשחק שוב, שני השחקנים שולחים "join" מחדש.
    game_reports.clear()
    for p in room:
        p.color = None
    room.clear()


# =====================================================================
#                           הפונקציה הראשית
# =====================================================================

async def handler(websocket):
    """מופעלת אוטומטית לכל דפדפן שמתחבר לשרת"""
    player = Player(websocket)
    failed_attempts = 0

    try:
        async for raw in websocket:
            # ממירים את ההודעה מטקסט ל-JSON. הודעה לא תקינה פשוט מתעלמים ממנה
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            msg_type = data.get("type")

            # שלב 1: עד שלא התחברו, מקבלים רק הודעות הרשמה / התחברות / אורח
            if not player.authenticated:
                ok = await handle_auth(player, data, failed_attempts)
                if not ok:
                    failed_attempts += 1
                    if failed_attempts >= MAX_FAILED_ATTEMPTS:
                        await websocket.close()
                        return
                continue

            # שלב 2: שחקן מחובר
            if msg_type == "join":
                await join_room(player)
            elif msg_type == "leave":
                await leave_room(player)
            elif msg_type == "game_over":
                await handle_game_over(player, data)
            elif player in room:
                # כל שאר ההודעות (מהלכים, סיום תור) מועברות ליריב כמו שהן, כמו קודם
                opponent = get_opponent(player)
                if opponent:
                    await opponent.ws.send(raw)

    except websockets.exceptions.ConnectionClosed:
        print(f"Player {player.username} disconnected.")

    finally:
        await leave_room(player)


async def main():
    await init_db()
    port = int(os.environ.get("PORT", 8765))
    async with websockets.serve(handler, "0.0.0.0", port):
        print(f"Server is running on ws://0.0.0.0:{port} ...")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
