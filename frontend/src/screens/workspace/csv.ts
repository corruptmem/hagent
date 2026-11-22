// A small CSV parser for the workspace preview (task-45). It follows RFC
// 4180: a comma between fields, double quotes around a field with a comma,
// a quote or a line break, and "" for a quote inside quotes.

/** The most columns that the preview keeps of each row. */
export const MAX_COLUMNS = 200;

export interface CsvTable {
  rows: string[][];
  /** True when the text has more rows than the cap. */
  more: boolean;
  /** True when a row had more than MAX_COLUMNS columns. */
  wide: boolean;
}

/** Parse at most `maxRows` rows of `text`. */
export function parseCsv(text: string, maxRows: number): CsvTable {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  let wide = false;
  let index = 0;
  const endField = () => {
    if (row.length < MAX_COLUMNS) row.push(field);
    else wide = true;
    field = "";
  };
  const endRow = () => {
    endField();
    rows.push(row);
    row = [];
  };
  while (index < text.length) {
    const char = text.charAt(index);
    if (quoted) {
      if (char === '"') {
        if (text[index + 1] === '"') {
          field += '"';
          index += 1;
        } else {
          quoted = false;
        }
      } else {
        field += char;
      }
    } else if (char === '"' && field === "") {
      quoted = true;
    } else if (char === ",") {
      endField();
    } else if (char === "\n" || char === "\r") {
      if (char === "\r" && text[index + 1] === "\n") index += 1;
      endRow();
      if (rows.length > maxRows) break;
    } else {
      field += char;
    }
    index += 1;
  }
  if (rows.length <= maxRows && (field !== "" || row.length > 0)) endRow();
  const more = rows.length > maxRows;
  return { rows: rows.slice(0, maxRows), more, wide };
}

/** The text up to the last line break, for a part that stops mid-row. */
export function wholeLines(text: string): string {
  const cut = text.lastIndexOf("\n");
  return cut < 0 ? "" : text.slice(0, cut + 1);
}
