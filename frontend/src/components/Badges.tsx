import { KIND_LABEL, STATUS_LABEL, typeColor } from "../lib/theme";

export function StatusBadge({ status }: { status: string }) {
  return <span className={`badge status-${status}`}>{STATUS_LABEL[status] ?? status}</span>;
}

export function KindBadge({ kind }: { kind: string }) {
  return <span className={`badge kind-${kind}`}>{KIND_LABEL[kind] ?? kind}</span>;
}

export function TypeChip({ type, count, active, onClick }:
  { type: string; count?: number; active?: boolean; onClick?: () => void }) {
  const Tag = onClick ? "button" : "span";
  return (
    <Tag className={`chip ${active === false ? "chip-off" : ""}`} onClick={onClick} type={onClick ? "button" : undefined}>
      <i style={{ background: typeColor(type) }} />
      {type}{count !== undefined && <em>{count}</em>}
    </Tag>
  );
}

export function Confidence({ value }: { value: number }) {
  return (
    <span className="conf" title={`Confidence ${(value * 100).toFixed(0)}%`}>
      <span className="track"><span style={{ width: `${Math.round(value * 100)}%` }} /></span>
      <b>{Math.round(value * 100)}%</b>
    </span>
  );
}
