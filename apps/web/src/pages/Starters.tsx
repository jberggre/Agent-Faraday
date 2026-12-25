// Examples on the Work landing. Picking one fills the message box; nothing is sent until the owner sends it.

export const STARTERS = [
  "Plan a week of dinners",
  "Write a refund request",
  "Turn my notes into a to-do list",
  "Make a yard sale web page",
  "Explain the files in this folder",
];

export function Starters({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="fa-starters" role="group" aria-label="Examples">
      {STARTERS.map((text) => (
        <button type="button" key={text} className="fa-ws-chip" onClick={() => onPick(text)}>
          {text}
        </button>
      ))}
    </div>
  );
}
