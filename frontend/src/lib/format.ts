/** Dollar amounts for cost estimates: tiny values keep 4 decimals. */
export function usd(v: number): string {
  return v === 0 ? "$0" : v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`;
}
