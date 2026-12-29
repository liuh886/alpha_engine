export function ReplayCaveat() {
  return (
    <p role="note" className="my-3 border-l-2 border-amber-500 pl-3 text-sm leading-5">
      <strong>US x1.3 · Historical replay only.</strong> Some targets lacked prices.
      The replay redistributed their weights across stocks with available returns.
      The chart cannot establish what the original portfolio would have earned at the next open.
    </p>
  );
}
