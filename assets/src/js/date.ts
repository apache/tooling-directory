// A moment as the pages show it: in the reader's own time zone, and in BAT's format - `Thu, 20 Mar 2025,
// 03:00` - so a time reads the same in both tools. No zone is written after it: every time on a page is in
// the reader's zone, and saying so on each would restate the browser's setting.

// BAT's names, which are date-fns's: en-GB writes September `Sept`
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const PARTS: Intl.DateTimeFormatOptions = {
  weekday: 'short',
  day: 'numeric',
  month: 'numeric',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23'
};

/** `iso` in the reader's time zone, or `timeZone` where one is given. */
export function formatInLocalTimeZone(iso: string, timeZone?: string): string {
  // en-GB for the order and the words the format has; the parts are put together here, so the punctuation
  // does not depend on the locale's own pattern
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-GB', { ...PARTS, timeZone })
      .formatToParts(new Date(iso))
      .map((part) => [part.type, part.value])
  );
  return `${parts.weekday}, ${parts.day} ${MONTHS[Number(parts.month) - 1]} ${parts.year}, ${parts.hour}:${parts.minute}`;
}
