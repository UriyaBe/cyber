# --- ייבוא ספריות (כלים מוכנים של פייתון) ---
import os           # ספרייה לקריאת משתני סביבה מהשרת (כמו מספר הפורט ש-Railway מקצה)
import asyncio      # ספרייה שמאפשרת לשרת לטפל בכמה שחקנים במקביל (אסינכרונית) בלי שהתוכנה תיתקע בהמתנה
import websockets   # ספרייה שיוצרת חיבור פתוח ודו-כיווני בזמן אמת בין הפייתון לדפדפן
import json         # ספרייה להמרת נתונים לפורמט טקסט אוניברסלי (JSON) שגם פייתון וגם JavaScript מבינים

# יצירת רשימה (מערך) ריקה שתשמור את כל השחקנים שמחוברים כרגע לשרת
connected_clients = []

# פונקציה שמופעלת אוטומטית בכל פעם ששחקן לוחץ על "play ONLINE!" בדפדפן.
# המילה async אומרת שזו פונקציה שיכולה לחכות לפעולות רשת, והמשתנה websocket מייצג את החיבור האישי של השחקן שהתחבר הרגע.
async def handler(websocket):
    
    # בדיקה: הפונקציה len בודקת כמה שחקנים כבר נמצאים ברשימה. אם יש 2 או יותר - החדר מלא.
    if len(connected_clients) >= 2:
        # שליחת הודעת שגיאה לדפדפן של השחקן השלישי שמנסה להיכנס
        # json.dumps הופך את המידע של פייתון לטקסט בפורמט JSON
        # המילה await אומרת לפייתון: "חכה שההודעה תישלח ברשת לפני שתמשיך לשורה הבאה"
        await websocket.send(json.dumps({"type": "error", "message": "Room is full. Game already started."}))
        # יציאה מהפונקציה (מנתק את השחקן השלישי ולא מכניס אותו למשחק)
        return

    # הוספת החיבור של השחקן החדש לתוך רשימת השחקנים המחוברים (append = הוסף לסוף הרשימה)
    connected_clients.append(websocket)
    
    # קביעת הצבע של השחקן: אם אורך הרשימה עכשיו הוא 1 (השחקן הראשון שהתחבר) הוא יקבל "white", אחרת (השחקן השני) יקבל "black"
    color = "white" if len(connected_clients) == 1 else "black"
    
    # שליחת הודעה מסוג "init" (אתחול) לדפדפן של השחקן עם הצבע שנקבע לו
    await websocket.send(json.dumps({"type": "init", "color": color}))
    
    # הדפסת עדכון בלוגים של השרת (כדי שתראה מי התחבר)
    print(f"Player connected and assigned color: {color}")

    # בדיקה: אם מספר השחקנים ברשימה הגיע ל-2, יש לנו שני שחקנים ואפשר להתחיל!
    if len(connected_clients) == 2:
        print("Both players connected - Game starting!")
        # לולאה שעוברת על כל שחקן (client) שנמצא ברשימת המחוברים
        for client in connected_clients:
            # שליחת הודעה מסוג "start" לשני השחקנים כדי שהדפדפנים שלהם יציגו את הלוח
            await client.send(json.dumps({"type": "start"}))

    # בלוק try: מנסה להריץ את הקוד הבא, ואם שחקן מתנתק פתאום (סוגר דפדפן), תופס את השגיאה כדי שהשרת לא יקרוס
    try:
        # לולאה שנשארת פתוחה ומחכה להודעות חדשות (מהלכים או סיום תור) שמגיעות מהשחקן הנוכחי
        async for message in websocket:
            # ברגע שהתקבלה הודעה מהשחקן, עוברים בלולאה על שני השחקנים שברשימה
            for client in connected_clients:
                # בודקים שהשחקן ברשימה הוא לא מי ששלח הרגע את ההודעה (כלומר, מוצאים את השחקן היריב)
                if client != websocket:
                    # מעבירים את ההודעה (המהלך או סיום התור) בדיוק כמו שהיא אל הדפדפן של היריב
                    await client.send(message)
                    
    # אם שחקן סגר את החלון או התנתק מהאינטרנט, הקוד קופץ לכאן ומדפיס שהשחקן התנתק
    except websockets.exceptions.ConnectionClosed:
        print(f"Player {color} disconnected.")
        
    # בלוק finally: מתבצע תמיד כששחקן מתנתק, כדי לנקות אחריו
    finally:
        # בדיקה אם השחקן שהתנתק עדיין רשום ברשימת המחוברים
        if websocket in connected_clients:
            # מחיקת השחקן מהרשימה (remove), כדי לפנות מקום בחדר לשחקנים חדשים
            connected_clients.remove(websocket)

# הפונקציה הראשית שמפעילה את השרת
async def main(): 
    # קורא את הפורט ש-Railway מקצה אוטומטית. אם מריצים מקומית במחשב, ישתמש ב-8765 כברירת מחדל.
    port = int(os.environ.get("PORT", 8765))
    # הקמת שרת WebSocket שמחבר כל לקוח חדש לפונקציה handler.
    # "0.0.0.0" אומר להאזין לכל החיבורים הנכנסים, ו-port הוא ערוץ התקשורת.
    async with websockets.serve(handler, "0.0.0.0", port):
        print(f"Server is running on ws://0.0.0.0:{port} ...")
        # פקודה שגורמת לשרת להישאר פתוח ולהמתין לנצח
        await asyncio.Future()

# תנאי סטנדרטי בפייתון שבודק שהקובץ הופעל ישירות, ומריץ את הפונקציה main
if __name__ == "__main__":
    asyncio.run(main())
