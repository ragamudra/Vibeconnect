export function Loader({ label = "Loading" }: { label?: string }) {
  return <div className="loader" role="status"><span />{label}…</div>;
}
export function ErrorBox({ message }: { message: string }) {
  return <div className="errorbox" role="alert">{message}</div>;
}
