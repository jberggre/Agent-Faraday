/** The owner's day from Google, as plain lines. Nothing here is sent anywhere. */

function localDay(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function eventDay(item) {
  const start = String(item?.start || "");
  if (item?.all_day) return start.slice(0, 10);
  const when = new Date(start);
  return Number.isNaN(when.getTime()) ? "" : localDay(when);
}

function from(item) {
  return item?.account ? ` [${item.account}]` : "";
}

function eventLine(item, today) {
  const day = eventDay(item);
  const when = new Date(String(item?.start || ""));
  const time = item?.all_day || Number.isNaN(when.getTime()) ? "all day" : when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  // A multi-day event that began earlier is still on today.
  const label = day <= today ? time : `${new Date(`${day}T12:00`).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })}, ${time}`;
  return `${label}: ${item?.title || "Untitled"}${item?.location ? ` (${item.location})` : ""}${from(item)}`;
}

function part(title, source, lines, empty) {
  // One account failing must not hide what the others said.
  if (source?.ok !== true) return { title, lines: [...lines, `Could not be read: ${source?.error || "no answer"}`] };
  return { title, lines: lines.length ? lines : [empty] };
}

function split(brief, now) {
  const today = localDay(now);
  const events = (brief?.calendar?.items || []).filter((item) => eventDay(item));
  return {
    today,
    soon: events.filter((item) => eventDay(item) <= today),
    later: events.filter((item) => eventDay(item) > today),
    tasks: brief?.tasks?.items || [],
    mail: brief?.mail?.items || [],
  };
}

export function daySections(brief, now = new Date()) {
  const { today, soon, later, tasks, mail } = split(brief, now);
  return [
    part("Today", brief?.calendar, soon.map((item) => eventLine(item, today)), "Nothing scheduled."),
    part("Later this week", brief?.calendar, later.map((item) => eventLine(item, today)), "Nothing scheduled."),
    part("Tasks", brief?.tasks, tasks.map((item) => `${item.title || "Untitled"}${item.overdue ? " (overdue)" : item.due ? `, due ${item.due}` : ""}${from(item)}`), "Nothing to do."),
    part("Unread mail", brief?.mail, mail.map((item) => `${item.from_name || item.from_address || "Unknown"}: ${item.subject || "(no subject)"}${from(item)}`), "Nothing unread."),
  ];
}

function count(number, one, many = `${one}s`) {
  return `${number} ${number === 1 ? one : many}`;
}

export function spokenDay(brief, now = new Date()) {
  const { soon, tasks, mail } = split(brief, now);
  const late = tasks.filter((item) => item.overdue).length;
  const said = [];
  // Some of it may have arrived: say what did, and that something did not.
  const tell = (source, items, sentence, name) => {
    if (source?.ok) said.push(sentence);
    else if (items.length) said.push(`${sentence} I could not read all of your ${name}.`);
    else said.push(`I could not read your ${name}.`);
  };
  tell(brief?.calendar, soon, `You have ${count(soon.length, "event")} today.`, "calendar");
  tell(brief?.tasks, tasks, `${count(tasks.length, "task")} open${late ? `, ${late} overdue` : ""}.`, "tasks");
  // Each reader takes at most eight, so eight or more is a floor.
  tell(brief?.mail, mail, `${mail.length >= 8 ? `At least ${mail.length} unread messages` : count(mail.length, "unread message")}.`, "mail");
  return said.join(" ");
}
