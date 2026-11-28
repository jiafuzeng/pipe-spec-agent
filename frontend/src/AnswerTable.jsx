import React from "react";

export default function AnswerTable({ columns, rows, display }) {
  return (
    <div className="answer-table-scroll" role="region" aria-label="回答表格" tabIndex={0}>
      <table>
        <thead><tr>{columns.map((label, i) => <th key={i} scope="col">{label}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) =>
          <tr key={i}>{row.map((value, j) => <td key={j}>{display(value)}</td>)}</tr>
        )}</tbody>
      </table>
    </div>
  );
}
