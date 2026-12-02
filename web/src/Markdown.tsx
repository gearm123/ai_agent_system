import { Fragment, type ReactNode } from "react";

// Small safe markdown renderer: builds React elements only (no raw HTML).
function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|(?<![\w])_([^_\s][^_]*)_(?![\w])|(https?:\/\/[^\s<]+[^\s<.,;:!?)])/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const k = key + "-" + i++;
    if (m[2]) out.push(<a key={k} href={m[2]} target="_blank" rel="noopener noreferrer">{m[1]}</a>);
    else if (m[3] || m[4]) out.push(<strong key={k}>{m[3] || m[4]}</strong>);
    else if (m[5] || m[6]) out.push(<em key={k}>{m[5] || m[6]}</em>);
    else if (m[7]) out.push(<a key={k} href={m[7]} target="_blank" rel="noopener noreferrer">{m[7]}</a>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function lines(block: string[], key: string): ReactNode[] {
  return block.flatMap((l, i) => [i ? <br key={key + "b" + i} /> : null, ...inline(l, key + "l" + i)]);
}

export function Markdown({ text }: { text: string }) {
  const rows = text.replace(/\r\n?/g, "\n").split("\n");
  const nodes: ReactNode[] = [];
  let para: string[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flushPara = () => { if (para.length) { nodes.push(<p key={"p" + nodes.length}>{lines(para, "p" + nodes.length)}</p>); para = []; } };
  const flushList = () => {
    if (!list) return;
    const k = "ul" + nodes.length;
    const items = list.items.map((it, i) => <li key={i}>{inline(it, k + i)}</li>);
    nodes.push(list.ordered ? <ol key={k}>{items}</ol> : <ul key={k}>{items}</ul>);
    list = null;
  };
  for (const row of rows) {
    const ul = /^\s*[-*•]\s+(.*)$/.exec(row);
    const ol = /^\s*\d+[.)]\s+(.*)$/.exec(row);
    if (ul || ol) {
      flushPara();
      const ordered = !!ol;
      if (list && list.ordered !== ordered) flushList();
      if (!list) list = { ordered, items: [] };
      list.items.push((ul || ol)![1]);
    } else if (!row.trim()) { flushPara(); flushList(); }
    else { flushList(); para.push(row); }
  }
  flushPara(); flushList();
  return <Fragment>{nodes}</Fragment>;
}
