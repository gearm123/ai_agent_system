import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

const strings = {
  en: {
    chat: "Chat", approvals: "Approvals", inbox: "Inbox", reports: "Reports", admin: "Admin",
    signIn: "Sign in", email: "Email", sendLink: "Email me a sign-in link",
    linkSent: "Check your email for a sign-in link.", choose: "Choose a company",
    signOut: "Sign out", language: "עברית", newChat: "New Chat", chatName: "Name (optional)", send: "Send",
    search: "Search chats", placeholder: "Send a message", followUp: "Send follow-up", threads: "Chats",
    deleteChat: "Delete chat", clearChats: "Clear all chats",
    confirmDelete: "Delete this chat? It is removed from the database.",
    confirmClear: "Delete every chat and the memory notes? This cannot be undone.",
    working: "is working on a reply", emptyThread: "Send a message to start. Your text and the reply stay in this thread.",
    thinking: "Thinking",
    stop: "Stop",
    stopping: "Stopping…",
    searching: "Searching {where}",
    searchingFor: "Searching {where} for {what}",
    checking: "Checking {where}",
    reading: "Reading from {where}",
    savingNote: "Saving a note",
    searchingNotes: "Looking through notes",
    calculating: "Calculating",
    passingOn: "Passing this to the team",
    askingAgent: "Asking {agent}",
    checkingTime: "Checking the time",
    checkingInvoices: "Checking open invoices",
    lookingUpOrder: "Looking up an order",
    lookingUpCustomer: "Looking up a customer",
    lookingUpPurchase: "Looking up a purchase order",
    summarizing: "Summarizing the business",
    calendar: "Calendar", mail: "email", uploads: "uploads", website: "the website", files: "your files",
    banner: "A team member has this conversation.", you: "You", agent: "Assistant", team: "Team",
    changesTitle: "Changes made", changeAccept: "Accept", changeAccepted: "Accepted", changeReverted: "Reverted", changeConflict: "Conflict: not reverted", changeCantUndo: "Can't be undone", changeFailed: "Revert failed",
    lineWaiting: "Waiting for approval", lineApproved: "Approved", lineDone: "Done", lineRejected: "Rejected", lineFailed: "Failed", details: "Details",
    approve: "Approve", editApprove: "Edit & approve", reject: "Reject", retry: "Retry", reason: "Reason", pending: "Pending", history: "History",
    open: "Open", markRead: "Mark as read", markAllRead: "Mark all as read", conversation: "Conversation",
    workerDown: "Background worker not running: approvals and notifications won't be processed",
    unassigned: "Unassigned", mine: "Mine", all: "All", claim: "Claim", release: "Release",
    reply: "Reply", note: "Internal note", suggest: "Suggest a reply", returnAgent: "Return to the agent",
    close: "Close", waiting: "Waiting", users: "Users", agents: "Agents", sources: "Sources",
    policies: "Policies", schedules: "Schedules", widgets: "Widgets", settings: "Settings",
    companies: "Companies", invite: "Invite", role: "Role", save: "Save", connect: "Connect",
    sync: "Sync now", usage: "Usage", activity: "Activity", briefings: "Briefings",
    google: "Sign in with Google", microsoft: "Sign in with Microsoft",
    notifications: "Notifications", noAccess: "This section is not available for your role.",
    emptyInbox: "Nothing is waiting in this list.", pickConversation: "Choose a conversation.",
    emptyReports: "Nothing here yet.", find: "Search",
    datingDrafts: "Dating drafts", skip: "Skip", dismiss: "Dismiss", endConversation: "End conversation", herMessages: "Her last messages", draft: "Draft", approveSend: "Approve & send", writeOwn: "Write my own", emptyDrafts: "No drafts are waiting.",
    kind_your_move: "Your move", kind_her_move: "Her move", kind_let_go: "Let it go",
    wpTitle: "Write policy", wpMode: "Default mode", wpModeApprove: "Approve every write", wpModeAuto: "Auto (review after)",
    wpDeletes: "Deletes always ask first", wpBulk: "Ask first when changing more than N records",
    wpRules: "Rules", wpRulesHelp: "A specific rule can let email or Drive actions run automatically; these can't be undone.",
    wpTool: "Tool", wpMethod: "Method", wpAnyMethod: "Any method", wpPath: "Path", wpDecision: "Decision",
    wpAuto: "Auto", wpApprove: "Approve", wpBlock: "Block", wpAdd: "Add rule", wpRemove: "Remove",
    wpPaths: "Write path mappings (JSON)", wpPathsHelp: "How a company API write can be undone: an update names its read path, a create names its delete path. Example:",
    wpBadJson: "Invalid JSON", wpNotList: "Write path mappings must be a JSON list", wpSaved: "Saved",
    extraInstructions: "Company instructions", extraInstructionsHelp: "Rules for all your assistants, e.g. tone, opening hours, what not to promise",
    dataTitle: "Data", dataExportHelp: "Download this company's data as a ZIP of JSON files. Passwords and tokens are not included.",
    dataExport: "Export", dataDelete: "Delete company", dataDeleteHelp: "Deletes the company, its users, chats and files. This cannot be undone. Type the company id to confirm:",
  },
  he: {
    datingDrafts: "טיוטות היכרויות", skip: "דלג", dismiss: "הסתר", endConversation: "סיים שיחה", herMessages: "ההודעות האחרונות שלה", draft: "טיוטה", approveSend: "אישור ושליחה", writeOwn: "לכתוב בעצמי", emptyDrafts: "אין טיוטות שממתינות.",
    kind_your_move: "התור שלך", kind_her_move: "התור שלה", kind_let_go: "לשחרר",
    chat: "צ׳אט", approvals: "אישורים", inbox: "פניות", reports: "דוחות", admin: "ניהול",
    signIn: "התחברות", email: "דוא״ל", sendLink: "שלחו לי קישור התחברות",
    linkSent: "קישור ההתחברות נשלח לדוא״ל.", choose: "בחרו חברה",
    signOut: "יציאה", language: "English", newChat: "שיחה חדשה", chatName: "שם (אופציונלי)", send: "שליחה",
    search: "חיפוש שיחות", placeholder: "שלחו הודעה", followUp: "המשך השיחה", threads: "שיחות",
    deleteChat: "מחיקת שיחה", clearChats: "מחיקת כל השיחות",
    confirmDelete: "למחוק את השיחה הזו? היא תוסר מהמסד.",
    confirmClear: "למחוק את כל השיחות ואת הערות הזיכרון? אי אפשר לבטל.",
    working: "מכין תשובה", emptyThread: "שלחו הודעה כדי להתחיל. הטקסט שלכם והתשובה נשארים בשיחה הזו.",
    thinking: "חושב",
    stop: "עצירה",
    stopping: "עוצר…",
    searching: "מחפש ב{where}",
    searchingFor: "מחפש ב{where}: {what}",
    checking: "בודק את {where}",
    reading: "קורא מ{where}",
    savingNote: "שומר הערה",
    searchingNotes: "מחפש בהערות",
    calculating: "מחשב",
    passingOn: "מעביר לצוות",
    askingAgent: "פונה אל {agent}",
    checkingTime: "בודק את השעה",
    checkingInvoices: "בודק חשבוניות פתוחות",
    lookingUpOrder: "מחפש הזמנה",
    lookingUpCustomer: "מחפש לקוח",
    lookingUpPurchase: "מחפש הזמנת רכש",
    summarizing: "מסכם את העסק",
    calendar: "היומן", mail: "הדוא״ל", uploads: "הקבצים", website: "האתר", files: "הקבצים",
    banner: "מישהו מהצוות מטפל בשיחה הזו.", you: "אני", agent: "העוזר", team: "צוות",
    changesTitle: "שינויים שבוצעו", changeAccept: "אישור", changeAccepted: "אושר", changeReverted: "בוטל", changeConflict: "התנגשות: לא בוטל", changeCantUndo: "לא ניתן לבטל", changeFailed: "הביטול נכשל",
    lineWaiting: "ממתין לאישור", lineApproved: "אושר", lineDone: "בוצע", lineRejected: "נדחה", lineFailed: "נכשל", details: "פרטים",
    approve: "אישור", editApprove: "עריכה ואישור", reject: "דחייה", retry: "ניסיון חוזר", reason: "סיבה", pending: "ממתינים", history: "היסטוריה",
    open: "פתיחה", markRead: "סמן כנקרא", markAllRead: "סמן הכל כנקרא", conversation: "שיחה",
    workerDown: "Background worker not running: approvals and notifications won't be processed",
    unassigned: "לא משויך", mine: "שלי", all: "הכל", claim: "לקחת", release: "לשחרר",
    reply: "תשובה", note: "הערה פנימית", suggest: "הצעת תשובה", returnAgent: "החזרה לעוזר",
    close: "סגירה", waiting: "המתנה", users: "משתמשים", agents: "עוזרים", sources: "מקורות",
    policies: "מדיניות", schedules: "לוחות זמנים", widgets: "ווידג׳טים", settings: "הגדרות",
    companies: "חברות", invite: "הזמנה", role: "תפקיד", save: "שמירה", connect: "חיבור",
    sync: "סנכרון עכשיו", usage: "שימוש", activity: "פעילות", briefings: "תדרוכים",
    google: "התחברות עם Google", microsoft: "התחברות עם Microsoft",
    notifications: "התראות", noAccess: "האזור הזה לא זמין לתפקיד שלך.",
    emptyInbox: "אין פניות ברשימה הזו.", pickConversation: "בחרו שיחה.",
    emptyReports: "אין כאן עדיין כלום.", find: "חיפוש",
    wpTitle: "מדיניות כתיבה", wpMode: "ברירת מחדל", wpModeApprove: "אישור לכל כתיבה", wpModeAuto: "אוטומטי (בדיקה לאחר מעשה)",
    wpDeletes: "מחיקות תמיד דורשות אישור", wpBulk: "לבקש אישור כשמשנים יותר מ-N רשומות",
    wpRules: "כללים", wpRulesHelp: "כלל מפורש יכול לאפשר לפעולות דוא״ל או Drive לרוץ אוטומטית; אי אפשר לבטל אותן.",
    wpTool: "כלי", wpMethod: "מתודה", wpAnyMethod: "כל מתודה", wpPath: "נתיב", wpDecision: "החלטה",
    wpAuto: "אוטומטי", wpApprove: "באישור", wpBlock: "חסום", wpAdd: "הוספת כלל", wpRemove: "הסרה",
    wpPaths: "מיפוי נתיבי כתיבה (JSON)", wpPathsHelp: "איך אפשר לבטל כתיבה ל-API של החברה: עדכון מציין נתיב קריאה, יצירה מציינת נתיב מחיקה. דוגמה:",
    wpBadJson: "JSON לא תקין", wpNotList: "מיפוי נתיבי הכתיבה חייב להיות רשימת JSON", wpSaved: "נשמר",
    extraInstructions: "הנחיות החברה", extraInstructionsHelp: "כללים לכל העוזרים שלכם, למשל טון, שעות פתיחה, מה לא להבטיח",
    dataTitle: "נתונים", dataExportHelp: "הורדת נתוני החברה כקובץ ZIP של קובצי JSON. סיסמאות ואסימונים לא נכללים.",
    dataExport: "ייצוא", dataDelete: "מחיקת החברה", dataDeleteHelp: "מוחק את החברה, המשתמשים, השיחות והקבצים. אי אפשר לבטל. הקלידו את מזהה החברה לאישור:",
  },
} as const;

export type Lang = keyof typeof strings;
type Key = keyof (typeof strings)["en"];

const Ctx = createContext<{ lang: Lang; t: (key: Key) => string; toggle: () => void }>({
  lang: "en",
  t: (key) => strings.en[key],
  toggle: () => undefined,
});

export function I18n({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>((localStorage.getItem("staff-lang") as Lang) || "en");
  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "he" ? "rtl" : "ltr";
    localStorage.setItem("staff-lang", lang);
  }, [lang]);
  return (
    <Ctx.Provider value={{ lang, t: (key) => strings[lang][key], toggle: () => setLang(lang === "en" ? "he" : "en") }}>
      {children}
    </Ctx.Provider>
  );
}

export function useI18n() {
  return useContext(Ctx);
}
