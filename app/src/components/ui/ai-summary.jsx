/** Renders the summary the intelligence endpoint returns: the model writes
 *  "Heading:" lines, which become bold lead-ins here rather than markup. */
const HEADINGS = /^\s*-?\s*(Orders|Profit|Mix|Now)\s*:\s*(.*)$/i;

export function AiSummary({ text }) {
  return (
    <div className="flex flex-col gap-3 text-[0.9rem] leading-[1.6]">
      {text.split('\n').filter(Boolean).map((line, i) => {
        const match = line.match(HEADINGS);
        if (match) {
          return (
            <p key={i}>
              <strong className="font-display text-[0.98rem] text-leaf">{match[1]}:</strong>{' '}
              {match[2]}
            </p>
          );
        }
        return <p key={i} className="text-[var(--ob-text-secondary)]">{line}</p>;
      })}
    </div>
  );
}
