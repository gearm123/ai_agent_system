/* The Word client tools: what the server's run asks this pane to do in the open document. */
declare global {
  // eslint-disable-next-line no-var
  var Word: any;
}

export interface Action { id: string; tool: string; args: Record<string, any> }

const supports = (version: string) => Boolean(window.Office?.context?.requirements?.isSetSupported("WordApi", version));

/** Sent with every message, so the server knows which tools to offer and what this Word can do. */
export function clientInfo(host: string) {
  const word = host === "Word";
  return {
    host,
    tracking: word && supports("1.4"),
    comments: word && supports("1.4"),
    document: String(window.Office?.context?.document?.url || "").slice(0, 500),
  };
}

class Refused extends Error {}

export async function runWordAction(tool: string, args: Record<string, any>): Promise<object> {
  try {
    return await window.Word.run((context: any) => (tool === "word_read" ? read(context, args) : edit(context, tool, args)));
  } catch (reason) {
    if (reason instanceof Refused) return { error: reason.message };
    return { error: `Word could not do this: ${reason instanceof Error ? reason.message : String(reason)}`.slice(0, 500) };
  }
}

async function load(context: any) {
  const paragraphs = context.document.body.paragraphs;
  paragraphs.load("items/text");
  const selection = context.document.getSelection();
  selection.load("text");
  const properties = supports("1.3") ? context.document.properties : null;
  properties?.load("title");
  await context.sync();
  const file = String(window.Office.context.document.url || "").split(/[\\/]/).pop() || "";
  return { paragraphs: paragraphs.items as any[], selection, title: String(properties?.title || file) };
}

async function read(context: any, args: Record<string, any>) {
  const { paragraphs, selection, title } = await load(context);
  const room = Number(args.max_chars) || 10000;
  if (args.scope === "selection") return { title, selection: String(selection.text).slice(0, room) };
  const first = Math.max(1, Number(args.start) || 1);
  const rows: { n: number; text: string }[] = [];
  let used = 0;
  let n = first;
  for (; n <= paragraphs.length && rows.length < (Number(args.limit) || 50); n += 1) {
    const text = String(paragraphs[n - 1].text);
    const size = text.length + 30;
    if (rows.length && used + size > room) break;
    rows.push({ n, text: text.slice(0, room) });
    used += size;
  }
  return { title, total_paragraphs: paragraphs.length, paragraphs: rows, ...(n <= paragraphs.length ? { next_start: n } : {}) };
}

/** The place an edit is about. */
async function target(context: any, tool: string, args: Record<string, any>) {
  const { paragraphs, selection, title } = await load(context);
  const where: string = args.target || args.position || (args.paragraph ? "paragraph" : "selection");
  if (where === "paragraph" || where === "before" || where === "after") {
    const paragraph = paragraphs[Number(args.paragraph) - 1];
    if (!paragraph) throw new Refused(`There is no paragraph ${args.paragraph}. Nothing was changed.`);
    return { title, where, paragraph, range: paragraph.getRange("Content"), current: String(paragraph.text) };
  }
  if (where === "search") {
    // "^" starts a special code in Word's search.
    const found = context.document.body.search(String(args.search).replace(/\^/g, "^^"), { matchCase: false });
    found.load("items/text");
    await context.sync();
    if (!found.items.length) throw new Refused("That text was not found in the document. Nothing was changed.");
    return { title, where, paragraph: null, range: found.items[0], current: String(found.items[0].text) };
  }
  if (tool === "word_replace" && !selection.text) throw new Refused("Nothing is selected in the document. Nothing was changed.");
  return { title, where, paragraph: null, range: selection, current: String(selection.text) };
}

async function edit(context: any, tool: string, args: Record<string, any>) {
  const probing = tool === "word_probe";
  const name = probing ? String(args.tool) : tool;
  const spot = await target(context, name, args);
  if (probing) return { found: true, current: spot.current.slice(0, 4000), title: spot.title };
  if (typeof args._expect === "string" && args._expect !== spot.current.slice(0, 4000)) {
    throw new Refused("The document changed since this edit was approved. Nothing was changed.");
  }
  const text = String(args.text);
  if (name === "word_comment") {
    if (!supports("1.4")) throw new Refused("This version of Word cannot add comments from an add-in.");
    spot.range.insertComment(text);
    await context.sync();
    return { applied: true, title: spot.title };
  }
  // Never edit untracked.
  if (args.track_changes !== true || !supports("1.4")) {
    throw new Refused("This version of Word cannot switch Track Changes on, so nothing was changed.");
  }
  const document = context.document;
  document.load("changeTrackingMode");
  await context.sync();
  const previous = document.changeTrackingMode;
  document.changeTrackingMode = "TrackAll";
  await context.sync();
  try {
    if (spot.where === "before" || spot.where === "after") {
      spot.paragraph.insertParagraph(text, spot.where === "before" ? "Before" : "After");
    } else {
      spot.range.insertText(text, name === "word_insert" ? "After" : "Replace");
    }
    await context.sync();
  } finally {
    document.changeTrackingMode = previous;
    await context.sync();
  }
  return { applied: true, tracked: true, title: spot.title };
}
