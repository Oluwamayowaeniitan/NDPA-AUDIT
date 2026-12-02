/* Project author: Oluwamayowa */

/*
 * Display stored UTC timestamps as Lagos (WAT) times.
 * Database timestamps remain in UTC.
 */

(() => {
  'use strict';

  const formatter = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Africa/Lagos',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23'
  });

  const stamp =
    /\b(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?:\s+UTC)?\b/g;

  function toLagos(date, hhmm) {
    const utc = new Date(`${date}T${hhmm}:00Z`);

    if (Number.isNaN(utc.valueOf())) {
      return `${date} ${hhmm} UTC`;
    }

    const parts = Object.fromEntries(
      formatter.formatToParts(utc)
        .filter(part => part.type !== 'literal')
        .map(part => [part.type, part.value])
    );

    return (
      `${parts.year}-${parts.month}-${parts.day} ` +
      `${parts.hour}:${parts.minute} WAT`
    );
  }

  function convertElement(element) {
    element.textContent = element.textContent.replace(
      stamp,
      (_, date, time) => toLagos(date, time)
    );
  }

  document.querySelectorAll(
    '.meta-list strong, ' +
    '.progress-foot span, ' +
    '.table-scroll td.micro, ' +
    '.confirmation-info strong'
  ).forEach(convertElement);

  // Convert the Deleted Items table date column.
  document.querySelectorAll('.table-scroll table').forEach(table => {
    const headers = [...table.querySelectorAll('thead th')];

    const index = headers.findIndex(
      th => th.textContent.trim() === 'Deleted UTC'
    );

    if (index < 0) return;

    headers[index].textContent = 'Deleted (Lagos / WAT)';

    table.querySelectorAll('tbody tr').forEach(tr => {
      const cell = tr.querySelectorAll('td')[index];
      if (cell) convertElement(cell);
    });
  });

  document.querySelectorAll('.confirmation-info span').forEach(
    label => {
      if (label.textContent.includes('(UTC)')) {
        label.textContent = 'Submitted (Lagos / WAT)';
      }
    }
  );
})();
