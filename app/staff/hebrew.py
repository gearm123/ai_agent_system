"""Hebrew for the server's messages to the staff app. English stays the default and the source text.

The staff app sends X-Staff-Lang. A message with no entry here is returned unchanged.
"""

from __future__ import annotations

import re

from fastapi import Request

HEADER = "x-staff-lang"

EXACT = {
    "A customer id is required.": "נדרש מזהה לקוח.",
    "A personal access key cannot use this endpoint.": "מפתח גישה אישי לא יכול להשתמש בפעולה הזו.",
    "A suggestion could not be drafted.": "לא ניתן היה לנסח הצעה.",
    "Access key not found.": "מפתח הגישה לא נמצא.",
    "Agent not found.": "העוזר לא נמצא.",
    "Approval not found.": "בקשת האישור לא נמצאה.",
    "Attach up to 5 files.": "אפשר לצרף עד 5 קבצים.",
    "Auth must be bearer, header:<Name>, query:<param>, basic or none.": "סוג ההזדהות חייב להיות bearer, header:<Name>, query:<param>, basic או none.",
    "Changes not found.": "השינויים לא נמצאו.",
    "Choose a company from the staff app.": "בחרו חברה באפליקציית הצוות.",
    "Choose a company.": "בחרו חברה.",
    "Choose a path under one of the allowed paths.": "בחרו נתיב שנמצא תחת אחד הנתיבים המותרים.",
    "Choose at least one data source.": "בחרו לפחות מקור מידע אחד.",
    "Choose one of the enabled agents.": "בחרו אחד מהעוזרים הפעילים.",
    "Choose the company again.": "בחרו את החברה מחדש.",
    "Company admin role is required.": "נדרשת הרשאת מנהל חברה.",
    "Conversation not found.": "השיחה לא נמצאה.",
    "Customer not found.": "הלקוח לא נמצא.",
    "Disconnect the Telegram bot first.": "קודם נתקו את בוט הטלגרם.",
    "Draft not found.": "הטיוטה לא נמצאה.",
    "Each origin needs a scheme, such as https://example.com.": "כל כתובת אתר צריכה פרוטוקול, למשל https://example.com.",
    "Enter a valid email address.": "הזינו כתובת דוא״ל תקינה.",
    "Enter a valid lead email.": "הזינו כתובת דוא״ל תקינה לפניות.",
    "Enter a valid website URL.": "הזינו כתובת אתר תקינה.",
    "Enter an email and a company role.": "הזינו דוא״ל ותפקיד בחברה.",
    "Enter the company name.": "הזינו את שם החברה.",
    "Give a URL, or a file or pasted text.": "תנו כתובת URL, או קובץ או טקסט מודבק.",
    "Google OAuth is not configured on this server.": "Google OAuth לא מוגדר בשרת הזה.",
    "Google OAuth is not configured. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET.": "Google OAuth לא מוגדר. הגדירו GOOGLE_OAUTH_CLIENT_ID ו־GOOGLE_OAUTH_CLIENT_SECRET.",
    "Microsoft OAuth is not configured. Set MICROSOFT_OAUTH_CLIENT_ID and MICROSOFT_OAUTH_CLIENT_SECRET.": "Microsoft OAuth לא מוגדר. הגדירו MICROSOFT_OAUTH_CLIENT_ID ו־MICROSOFT_OAUTH_CLIENT_SECRET.",
    "Google sign-in is not configured.": "הכניסה עם Google לא מוגדרת.",
    "Microsoft sign-in is not configured.": "הכניסה עם Microsoft לא מוגדרת.",
    "Invalid API key.": "מפתח ה־API שגוי או שפג תוקף החיבור.",
    "Invite not found.": "ההזמנה לא נמצאה.",
    "Match not found.": "ההתאמה לא נמצאה.",
    "Mode must be mock or live.": "המצב חייב להיות mock או live.",
    "No active account uses that email.": "אין חשבון פעיל עם כתובת הדוא״ל הזו.",
    "No text was found.": "לא נמצא טקסט.",
    "Note not found.": "ההערה לא נמצאה.",
    "Only the assignee can release this conversation.": "רק מי שהשיחה משויכת אליו יכול לשחרר אותה.",
    "Platform admin role is required.": "נדרשת הרשאת מנהל פלטפורמה.",
    "Policy not found.": "הכלל לא נמצא.",
    "Run not found.": "ההרצה לא נמצאה.",
    "Schedule not found.": "המשימה המתוזמנת לא נמצאה.",
    "Send the customer a connect link from their setup page instead.": "במקום זאת שלחו ללקוח קישור חיבור מדף ההקמה שלו.",
    "Set API_KEY before making a connect link.": "הגדירו API_KEY לפני יצירת קישור חיבור.",
    "Set API_KEY before opening a consent screen.": "הגדירו API_KEY לפני פתיחת מסך ההסכמה.",
    "Set either an agent or a job kind.": "הגדירו עוזר או סוג משימה.",
    "Sign in again.": "היכנסו מחדש.",
    "Sign in to the staff app to do this.": "כדי לעשות זאת היכנסו לאפליקציית הצוות.",
    "Someone else already claimed this conversation.": "מישהו אחר כבר לקח את השיחה.",
    "Status must be open or closed.": "המצב חייב להיות פתוח או סגור.",
    "Support or manager role is required.": "נדרש תפקיד תמיכה או מנהל.",
    "That company is not available for this email.": "החברה הזו לא זמינה לכתובת הדוא״ל הזו.",
    "That email is already at this company.": "כתובת הדוא״ל הזו כבר קיימת בחברה.",
    "That source is not enabled.": "המקור הזה לא מופעל.",
    "That user id belongs to another company.": "מזהה המשתמש שייך לחברה אחרת.",
    "That URL is not allowed.": "הכתובת הזו אינה מותרת.",
    "The URL could not be read.": "לא ניתן היה לקרוא את הכתובת.",
    "The auth style is not one that is supported.": "סוג ההזדהות אינו נתמך.",
    "The consent screen did not return a code.": "מסך ההסכמה לא החזיר קוד.",
    "The cron expression is not valid.": "ביטוי ה־cron אינו תקין.",
    "The dating coach is not enabled for this company.": "מאמן ההיכרויות לא מופעל בחברה הזו.",
    "The document has no endpoints.": "במסמך אין נקודות קצה.",
    "The document is too large.": "המסמך גדול מדי.",
    "The file is empty.": "הקובץ ריק.",
    "The file is larger than 20 MB.": "הקובץ גדול מ־20MB.",
    "The image is larger than 7 MB.": "התמונה גדולה מ־7MB.",
    "The image is not valid base64.": "קידוד התמונה אינו תקין.",
    "The job kind must be sync_knowledge.": "סוג המשימה חייב להיות sync_knowledge.",
    "The message is empty.": "ההודעה ריקה.",
    "The schedule could not be calculated.": "לא ניתן היה לחשב את התזמון.",
    "The security token is missing.": "חסר אסימון אבטחה. רעננו את הדף.",
    "The setup helper could not be reached. Try again.": "לא ניתן היה להגיע לעוזר ההקמה. נסו שוב.",
    "The setup helper is not configured.": "עוזר ההקמה לא מוגדר.",
    "The setup helper's answer was not valid. Try again, or fill the fields by hand.": "תשובת עוזר ההקמה לא הייתה תקינה. נסו שוב או מלאו את השדות ידנית.",
    "The sign-in provider did not return an email.": "ספק הכניסה לא החזיר כתובת דוא״ל.",
    "The sign-in provider rejected the request.": "ספק הכניסה דחה את הבקשה.",
    "The website source is not enabled.": "מקור האתר לא מופעל.",
    "There is nothing to send in this draft.": "אין מה לשלוח בטיוטה הזו.",
    "These changes were already decided.": "כבר התקבלה החלטה על השינויים האלה.",
    "This agent is not enabled for you.": "העוזר הזה לא מופעל עבורכם.",
    "This bot is already connected to another company.": "הבוט הזה כבר מחובר לחברה אחרת.",
    "This chat can only use one agent.": "בצ׳אט הזה אפשר להשתמש בעוזר אחד בלבד.",
    "This chat is not available.": "הצ׳אט הזה לא זמין.",
    "This company does not have this agent.": "לחברה הזו אין את העוזר הזה.",
    "This company has no Telegram bot.": "לחברה הזו אין בוט טלגרם.",
    "This connection link is invalid or expired.": "קישור החיבור שגוי או שפג תוקפו.",
    "This conversation is not with the team.": "השיחה הזו לא נמצאת אצל הצוות.",
    "This customer does not have this agent.": "ללקוח הזה אין את העוזר הזה.",
    "This is not a Telegram bot token.": "זה לא אסימון של בוט טלגרם.",
    "This key belongs to another company.": "המפתח הזה שייך לחברה אחרת.",
    "This key belongs to another user.": "המפתח הזה שייך למשתמש אחר.",
    "This match is closed.": "ההתאמה הזו סגורה.",
    "This section is not available for your role.": "האזור הזה לא זמין לתפקיד שלכם.",
    "This sign-in has expired.": "תוקף הכניסה פג.",
    "This sign-in is not valid.": "הכניסה אינה תקפה.",
    "This sign-in link is not valid.": "קישור הכניסה אינו תקף.",
    "This thread belongs to another agent.": "השרשור הזה שייך לעוזר אחר.",
    "This user has no role at this company.": "למשתמש הזה אין תפקיד בחברה.",
    "Too many attempts, try again in a few minutes.": "יותר מדי ניסיונות. נסו שוב בעוד כמה דקות.",
    "Too many redirects.": "יותר מדי הפניות.",
    "Pick at least one tag or path.": "בחרו לפחות תגית או נתיב אחד.",
    "Type the company id to confirm.": "הקלידו את מזהה החברה לאישור.",
    "Unknown platform.": "פלטפורמה לא מוכרת.",
    "Use a company access key.": "השתמשו במפתח גישה של חברה.",
    "User not found.": "המשתמש לא נמצא.",
    "Widget not found.": "הווידג׳ט לא נמצא.",
    "You cannot approve your own request.": "אי אפשר לאשר בקשה של עצמכם.",
    "Your role cannot approve this action.": "התפקיד שלכם לא יכול לאשר את הפעולה הזו.",
    "Your role cannot see this approval.": "התפקיד שלכם לא יכול לצפות בבקשת האישור הזו.",
    # settings validation
    "method must be POST, PUT or PATCH": "השיטה חייבת להיות POST, ‏PUT או PATCH",
    "read_only is only for a POST, without read or delete": "read_only מותר רק ל־POST, בלי read או delete",
    "give either read or delete": "יש לתת read או delete, אחד מהם",
    "delete is only for a POST that creates a record": "delete מותר רק ל־POST שיוצר רשומה",
    "read uses a name that path does not have": "read משתמש בשם שאינו קיים בנתיב",
    "Field required": "שדה חובה",
    # API import warnings
    "The API uses OAuth. Paste a long-lived access token as the secret, if the API gives one.": "ה־API משתמש ב־OAuth. אם ה־API מספק אסימון גישה ארוך טווח, הדביקו אותו כסוד.",
    "No supported auth style was found in the document. Check it.": "לא נמצא במסמך סוג הזדהות נתמך. בדקו אותו.",
    "The document gives no absolute base URL. Fill it in.": "במסמך אין כתובת בסיס מלאה. מלאו אותה.",
    "The text is long; only the first part was read.": "הטקסט ארוך; נקרא רק החלק הראשון.",
    "No usable base URL was proposed. Fill it in.": "לא הוצעה כתובת בסיס שימושית. מלאו אותה.",
    # sources
    "Company API is not configured": "ה־API של החברה לא מוגדר",
    "Drive is not configured": "Drive לא מוגדר",
    "Email is not configured": "הדוא״ל לא מוגדר",
    "This company's website is not configured.": "אתר החברה לא מוגדר.",
    "Gmail is not configured": "Gmail לא מוגדר",
    "Google Calendar is not configured": "יומן Google לא מוגדר",
    "Outlook mail is not configured": "דואר Outlook לא מוגדר",
    "Outlook calendar is not configured": "יומן Outlook לא מוגדר",
    "Source is not enabled.": "המקור לא מופעל.",
    "The worker stopped before this refresh finished.": "תהליך הרקע נעצר לפני שהרענון הסתיים.",
    "No files found in the limited Drive folders. Check the folder IDs under Advanced: Drive folder limits, or save {} to sync the whole account.": "לא נמצאו קבצים בתיקיות Drive שהוגדרו. בדקו את מזהי התיקיות תחת מתקדם: הגבלת תיקיות Drive, או שמרו {} כדי לסנכרן את כל החשבון.",
    "Google returned no files for this account. Check that the connected Google account is the one that holds the files, then reconnect Google if needed.": "Google לא החזיר קבצים לחשבון הזה. ודאו שחשבון Google המחובר הוא זה שמכיל את הקבצים, וחברו מחדש אם צריך.",
}

# A message with a variable part. {0}, {1} are the parts; those listed in the last field are translated too.
PATTERNS = [
    (r"Approval is already (\w+)\.", "בקשת האישור כבר במצב {0}.", ()),
    (r"This draft is (\w+)\.", "הטיוטה במצב {0}.", ()),
    (r"The mock dataset must be empty or (.+)\.", "מאגר ההדגמה חייב להיות ריק או {0}.", ()),
    (r"Unknown agents: (.+)", "עוזרים לא מוכרים: {0}", ()),
    (r"Unknown data sources: (.+)", "מקורות מידע לא מוכרים: {0}", ()),
    (r"These sources do not use this login: (.+)", "המקורות האלה לא משתמשים בחיבור הזה: {0}", ()),
    (r"A write path is not valid: (.+)", "נתיב כתיבה אינו תקין: {0}", (0,)),
    (r"Value error, (.+)", "{0}", (0,)),
    (r"Not a usable allowed path: (.+)", "נתיב מותר שאינו שמיש: {0}", ()),
    (r"The URL returned (\d+)\.", "הכתובת החזירה {0}.", ()),
    (r"(\d+) endpoints are selected\. Pick at most (\d+)\.", "נבחרו {0} נקודות קצה. בחרו לכל היותר {1}.", ()),
    (r"(.+) has no fixed first part, so it was not allowed\.", "ל־{0} אין חלק ראשון קבוע, ולכן הוא לא הותר.", ()),
    (r"Allowing (.+) allows everything under (.+)\.", "התרת {0} מתירה כל מה שתחת {1}.", ()),
    (r"(.+) has no matching delete, so it waits for approval\.", "ל־{0} אין delete תואם, ולכן הוא ממתין לאישור.", ()),
    (r"(.+) has no GET on the same path, so it waits for approval\.", "ל־{0} אין GET באותו נתיב, ולכן הוא ממתין לאישור.", ()),
    (r"String should have at least (\d+) characters?", "נדרשים לפחות {0} תווים", ()),
    (r"String should have at most (\d+) characters?", "מותרים לכל היותר {0} תווים", ()),
    (r"String should match pattern '(.+)'", "הטקסט חייב להתאים לתבנית '{0}'", ()),
    (r"Input should be (.+)", "הערך צריך להיות {0}", ()),
    (r"Telegram (\w+) failed: (.+)", "פעולת טלגרם {0} נכשלה: {1}", ()),
    (r"Company API returned (\d+)(.*)", "ה־API של החברה החזיר {0}{1}", ()),
    (r"The company API could not be reached \((\w+)\)\.", "לא ניתן היה להגיע ל־API של החברה ({0}).", ()),
    (r"Sync stopped: (.+)", "הסנכרון נעצר: {0}", (0,)),
    (r"No pages found\. (.+?) (The sitemap lists \d+ pages\.|No sitemap with pages was found\.)", "לא נמצאו דפים. {0} {1}", (0, 1)),
    (r"The sitemap lists (\d+) pages\.", "במפת האתר רשומים {0} דפים.", ()),
    (r"No sitemap with pages was found\.", "לא נמצאה מפת אתר עם דפים.", ()),
    (r"(\d+) of the pages read are empty JavaScript app shells: .+", "{0} מהדפים שנקראו הם מעטפות JavaScript ריקות: הטקסט מופיע רק אחרי הרצת סקריפטים, ובשרת הזה אין דפדפן להציג אותם. הגישו דפים מוכנים מראש ורשמו אותם ב־sitemap.xml.", ()),
    (r"(\d+) pages were read but none had readable text\.", "נקראו {0} דפים ובאף אחד לא היה טקסט קריא.", ()),
    (r"(\d+) pages were read and all are marked noindex\.", "נקראו {0} דפים וכולם מסומנים noindex.", ()),
    (r"No page could be read\.", "לא ניתן היה לקרוא אף דף.", ()),
    (r"(\S+) is not a reachable public address\.?", "{0} אינה כתובת ציבורית נגישה.", ()),
    (r"(\S+) could not be fetched \((\w+)\)\.?", "לא ניתן היה להביא את {0} ({1}).", ()),
    (r"(\S+) answered HTTP (\d+)\.?", "{0} ענה HTTP {1}.", ()),
]


def wants_hebrew(request: Request) -> bool:
    return request.headers.get(HEADER, "").strip().lower() == "he"


def translate(message: str) -> str:
    if message in EXACT:
        return EXACT[message]
    for pattern, template, nested in PATTERNS:
        found = re.fullmatch(pattern, message, re.DOTALL)
        if found:
            parts = [translate(part) if index in nested else part for index, part in enumerate(found.groups())]
            return template.format(*parts)
    return message


def localized(request: Request, message):
    """The message in the staff app's language. Anything but text is kept."""
    return translate(message) if isinstance(message, str) and wants_hebrew(request) else message
