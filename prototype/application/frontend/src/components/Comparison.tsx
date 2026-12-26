export function Comparison({ before, after, beforeTitle = "До", afterTitle = "После" }: {
  before: string; after: string; beforeTitle?: string; afterTitle?: string;
}) {
  const left = Array.from(before);
  const right = Array.from(after);
  let start = 0;
  let commonEnd = 0;
  const common = Math.min(left.length, right.length);
  while (start < common && left[start] === right[start]) start++;
  while (commonEnd < common - start && left[left.length - commonEnd - 1] === right[right.length - commonEnd - 1]) commonEnd++;
  const prefix = left.slice(0, start).join("");
  const suffix = commonEnd ? left.slice(-commonEnd).join("") : "";
  const removed = left.slice(start, left.length - commonEnd).join("");
  const added = right.slice(start, right.length - commonEnd).join("");
  return <div className="compare">
    <div><h3>{beforeTitle}</h3><pre>{prefix}{removed && <del>{removed}</del>}{suffix}</pre></div>
    <div><h3>{afterTitle}</h3><pre>{prefix}{added && <ins>{added}</ins>}{suffix}</pre></div>
  </div>;
}
