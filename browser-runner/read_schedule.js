({ columns, accountSelector, rowLimit, cellLimit, textLimit }) => {
  function visible(element) {
    if (!(element instanceof HTMLElement) || element.getClientRects().length === 0) return false;
    const style = getComputedStyle(element);
    return style.visibility === "visible" && style.opacity !== "0";
  }

  function clean(value) {
    return value.replace(/\s+/gu, " ").trim();
  }

  const accounts = Array.from(document.querySelectorAll(accountSelector))
    .filter(visible)
    .map(element => clean(element.getAttribute("data-sequence-account") ?? element.innerText))
    .filter(Boolean);
  const account = accounts[0];
  if (!account || accounts.some(candidate => candidate !== account)) return { error: "login_required" };
  if (columns === null) return { account: account.slice(0, 200) };

  function hasColumns(headers) {
    return columns.every(column => headers.filter(header => header === column).length === 1);
  }

  function readCards(container) {
    const rows = Array.from(container.querySelectorAll("[data-sequence-read-row]"))
      .filter(row => visible(row) && row.closest("[data-sequence-read-table]") === container);
    const declared = (container.getAttribute("data-sequence-read-table") ?? "")
      .split(",")
      .map(clean)
      .filter(Boolean);
    if (declared.length && !hasColumns(declared)) return null;
    if (!rows.length) return declared.length ? [] : null;

    const matches = [];
    for (const row of rows) {
      const cells = Array.from(row.querySelectorAll("[data-sequence-read-column]"))
        .filter(cell => visible(cell) && cell.closest("[data-sequence-read-row]") === row);
      const names = cells.map(cell => cell.getAttribute("data-sequence-read-column"));
      if (!hasColumns(names)) return null;
      matches.push(columns.map(column => cells[names.indexOf(column)]));
      if (matches.length > rowLimit) break;
    }
    return matches;
  }

  function readTable(table) {
    const head = table.tHead;
    const header = head ? head.rows[0] : table.rows[0];
    if (!header || (head && head.rows.length !== 1) || !visible(header)) return null;

    const headerCells = Array.from(header.cells);
    if (headerCells.some(cell => cell.tagName !== "TH" || cell.colSpan !== 1 || cell.rowSpan !== 1)) return null;
    const names = headerCells.map(cell => (visible(cell) ? clean(cell.innerText) : null));
    if (!hasColumns(names)) return null;

    const positions = columns.map(column => names.indexOf(column));
    const matches = [];
    for (const row of table.rows) {
      if (row === header || row.parentElement?.tagName === "TFOOT" || !visible(row)) continue;
      if (
        row.cells.length !== headerCells.length
        || Array.from(row.cells).some(cell => cell.colSpan !== 1 || cell.rowSpan !== 1)
      ) return null;
      const cells = positions.map(index => row.cells[index]);
      if (!cells.every(visible)) return null;
      matches.push(cells);
      if (matches.length > rowLimit) break;
    }
    return matches;
  }

  const cards = Array.from(document.querySelectorAll("[data-sequence-read-table]")).filter(visible);
  const matches = cards.length
    ? cards.map(readCards)
    : Array.from(document.querySelectorAll("table")).filter(visible).map(readTable);
  const readable = matches.filter(rows => rows !== null);
  if (readable.length !== 1) return { error: "unreadable_table" };
  if (readable[0].length > rowLimit) return { error: "read_limit" };

  let size = 0;
  const rows = [];
  for (const row of readable[0]) {
    const values = [];
    for (const cell of row) {
      const value = clean(cell.innerText);
      const length = Array.from(value).length;
      size += length;
      if (length > cellLimit || size > textLimit) return { error: "read_limit" };
      values.push(value);
    }
    rows.push(values);
  }
  return { account: account.slice(0, 200), columns, rows };
}
