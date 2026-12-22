import { useMemo } from "react";

type ExcerptPart = { kind: "text"; value: string } | { kind: "table"; rows: { header: boolean; cells: string[] }[] };

function extractText(markup: string): string {
  const spacedMarkup = markup
    .replace(/<\/t[dh]\s*>/gi, " | ")
    .replace(/<\/(?:tr|p|div|li|h[1-6])\s*>/gi, "\n")
    .replace(/<br\s*\/?\s*>/gi, "\n");
  const doc = new DOMParser().parseFromString(spacedMarkup, "text/html");
  doc.querySelectorAll("script, style, iframe, svg").forEach((node) => node.remove());
  return (doc.body.textContent ?? "")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\s*\|\s*(?:\n|$)/g, "\n")
    .replace(/\n{3,}/g, "\n\n").trim();
}

export function parseSourceExcerpt(content: string): ExcerptPart[] {
  const parts: ExcerptPart[] = [];
  const tablePattern = /<table\b[^>]*>[\s\S]*?<\/table\s*>/gi;
  let lastIndex = 0;
  for (const match of content.matchAll(tablePattern)) {
    const plain = extractText(content.slice(lastIndex, match.index));
    if (plain) parts.push({ kind: "text", value: plain });
    const doc = new DOMParser().parseFromString(match[0], "text/html");
    const rows = Array.from(doc.querySelectorAll("tr"), (row) => ({
      header: row.querySelector("th") !== null,
      cells: Array.from(row.querySelectorAll("th, td"), (cell) => cell.textContent?.trim() ?? ""),
    })).filter((row) => row.cells.length > 0);
    if (rows.length) parts.push({ kind: "table", rows });
    lastIndex = match.index + match[0].length;
  }
  const tail = extractText(content.slice(lastIndex));
  if (tail) parts.push({ kind: "text", value: tail });
  return parts;
}

export function SourceExcerpt({ content }: { content: string }) {
  const parts = useMemo(() => parseSourceExcerpt(content), [content]);
  return (
    <div className="space-y-2 text-slate-700">
      {parts.map((part, index) => part.kind === "text" ? (
        <p key={index} className="whitespace-pre-wrap leading-relaxed">{part.value}</p>
      ) : (
        <div key={index} className="max-w-full overflow-x-auto rounded-md border border-slate-200">
          <table className="w-full min-w-max border-collapse text-left text-xs">
            <tbody>
              {part.rows.map((row, rowIndex) => (
                <tr key={rowIndex} className="border-b border-slate-100 last:border-0">
                  {row.cells.map((cell, cellIndex) => row.header ? (
                    <th key={cellIndex} scope="col" className="bg-slate-50 px-2 py-1.5 font-semibold text-slate-900">{cell}</th>
                  ) : (
                    <td key={cellIndex} className="px-2 py-1.5 align-top">{cell}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}
