/* The Excel client tools: what the server asks this pane to do in the open workbook. */
declare global {
  // eslint-disable-next-line no-var
  var Excel: any;
}

const MAX_BEFORE_CHARS = 100_000; // the old contents must fit in the answer, or Reject could not restore them
const MAX_READ_CELLS = 2000;

class Refused extends Error {}

export async function runExcelAction(tool: string, args: Record<string, any>): Promise<object> {
  try {
    return await window.Excel.run((context: any) => {
      if (tool === "excel_read") return read(context, args);
      if (tool === "excel_restore") return restore(context, args);
      return write(context, tool, args);
    });
  } catch (reason) {
    if (reason instanceof Refused) return { error: reason.message };
    return { error: `Excel could not do this: ${reason instanceof Error ? reason.message : String(reason)}`.slice(0, 500) };
  }
}

const title = () => String(window.Office.context.document.url || "").split(/[\\/]/).pop() || "";

const rangeOf = (context: any, args: Record<string, any>) =>
  context.workbook.worksheets.getItem(String(args.sheet)).getRange(String(args.address));

async function read(context: any, args: Record<string, any>) {
  const sheets = context.workbook.worksheets;
  sheets.load("items/name");
  const address = String(args.address || "");
  const bang = address.lastIndexOf("!");
  const name = bang >= 0 ? address.slice(0, bang).replace(/^'|'$/g, "").replace(/''/g, "'") : String(args.sheet || "");
  const sheet = name ? sheets.getItem(name) : sheets.getActiveWorksheet();
  const range = args.scope === "selection" ? context.workbook.getSelectedRange()
    : args.scope === "range" ? sheet.getRange(address.slice(bang + 1))
    : sheet.getUsedRange();
  range.load("address,rowCount,columnCount");
  range.worksheet.load("name");
  await context.sync();

  const first = Math.max(1, Number(args.start) || 1);
  if (first > range.rowCount) throw new Refused(`The range has ${range.rowCount} rows.`);
  if (range.columnCount > MAX_READ_CELLS) throw new Refused("That range is too wide. Read fewer columns.");
  let take = Math.min(Number(args.limit) || 50, range.rowCount - first + 1, Math.floor(MAX_READ_CELLS / range.columnCount));
  const rows = (count: number) => range.getRow(first - 1).getResizedRange(count - 1, 0);
  let part = rows(take);
  part.load("address,values,formulas");
  await context.sync();

  const room = (Number(args.max_chars) || 10000) * 0.8;
  let used = 0;
  let fits = 0;
  while (fits < take) {
    used += JSON.stringify([part.values[fits], part.formulas[fits]]).length;
    if (used > room) break;
    fits += 1;
  }
  if (!fits) throw new Refused("One row is too large to return. Read fewer columns.");
  const values = part.values.slice(0, fits);
  const formulas = part.formulas.slice(0, fits);
  if (fits < take) {
    take = fits;
    part = rows(take);
    part.load("address");
    await context.sync();
  }
  const next = first + take;
  return {
    title: title(), sheets: sheets.items.map((item: any) => item.name), sheet: range.worksheet.name,
    address: part.address, range_address: range.address, total_rows: range.rowCount, values, formulas,
    ...(next <= range.rowCount ? { next_start: next } : {}),
  };
}

/** Writes the cells and returns what they held before. `excel_probe` only looks, for the approval card. */
async function write(context: any, tool: string, args: Record<string, any>) {
  const range = rangeOf(context, args);
  range.load("values,formulas,rowCount,columnCount");
  await context.sync();
  const cells = args.values as unknown[][];
  if (cells.length !== range.rowCount || cells.some((row) => row.length !== range.columnCount)) {
    throw new Refused("The values do not match the shape of the range. Nothing was changed.");
  }
  const before = { values: range.values, formulas: range.formulas };
  if (JSON.stringify(before).length > MAX_BEFORE_CHARS) {
    throw new Refused("The range holds too much text to keep for undo. Write a smaller range. Nothing was changed.");
  }
  const current = JSON.stringify(before.formulas);
  if (tool === "excel_probe") return { current, title: title() };
  if (typeof args._expect === "string" && args._expect !== current) {
    throw new Refused("The cells changed since this write was approved. Nothing was changed.");
  }
  range.formulas = cells;
  await context.sync();
  range.load("values,formulas");
  await context.sync();
  return { applied: true, title: title(), before, values: range.values, formulas: range.formulas };
}

/** Undo: only while the cells still hold what was written. */
async function restore(context: any, args: Record<string, any>) {
  const range = rangeOf(context, args);
  range.load("formulas");
  await context.sync();
  if (JSON.stringify(range.formulas) !== JSON.stringify(args.expect)) return { conflict: true };
  range.formulas = args.formulas;
  await context.sync();
  return { restored: true };
}
