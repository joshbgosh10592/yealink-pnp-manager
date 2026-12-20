// Preserve the server's UTC fallback if the browser lacks time zone support.
function localizeTimes() {
  if (!window.Intl) return;
  const clock = new Intl.DateTimeFormat("en-US", {
    year: "numeric", month: "2-digit", day: "2-digit", hourCycle: "h23",
    hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short"
  });
  const zone = clock.resolvedOptions().timeZone;
  if (!zone || !clock.formatToParts) return;
  for (const element of document.querySelectorAll("time[data-epoch]")) {
    const date = new Date(Number(element.dataset.epoch) * 1000);
    if (!Number.isFinite(date.getTime())) continue;
    const p = Object.fromEntries(clock.formatToParts(date).map(part => [part.type, part.value]));
    if (!element.title) element.title = element.textContent;
    element.textContent = `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second} ${p.timeZoneName}`;
  }
  document.getElementById("display-zone").textContent = zone;
}
localizeTimes();
document.addEventListener('ypm:update', localizeTimes);
