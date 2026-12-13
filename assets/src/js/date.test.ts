import { describe, expect, it } from 'vitest';
import { formatInLocalTimeZone } from '@/js/date';

describe('formatInLocalTimeZone', () => {
  it("writes a moment in BAT's format", () => {
    expect(formatInLocalTimeZone('2025-03-20T03:00:00+00:00', 'UTC')).toBe('Thu, 20 Mar 2025, 03:00');
  });

  it('writes it in the zone it is asked for, which may be another day', () => {
    expect(formatInLocalTimeZone('2025-03-20T03:00:00+00:00', 'America/Los_Angeles')).toBe('Wed, 19 Mar 2025, 20:00');
  });

  it('names each month as BAT does, September as Sep', () => {
    const months = Array.from({ length: 12 }, (_, month) =>
      formatInLocalTimeZone(`2025-${String(month + 1).padStart(2, '0')}-15T12:00:00+00:00`, 'UTC').split(' ')[2]
    );
    expect(months).toEqual(['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']);
  });

  it('writes midnight as 00, not 24', () => {
    expect(formatInLocalTimeZone('2025-03-20T00:05:00+00:00', 'UTC')).toBe('Thu, 20 Mar 2025, 00:05');
  });
});
