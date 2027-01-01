'use strict';
const $ = id => document.getElementById(id);
async function go(address) {
  $('go').disabled = $('here').disabled = true; $('said').textContent = 'Checking…';
  const r = await window.arthurConnect.to(address);
  if (r && r.error) { $('said').textContent = r.error; $('go').disabled = $('here').disabled = false; $('address').focus(); }
}
$('form').addEventListener('submit', e => { e.preventDefault(); go($('address').value); });
$('here').addEventListener('click', () => go('here'));
window.arthurConnect.now().then(now => {
  const local = /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])/.test(now.url);
  $('here').hidden = local;
  if (!local) $('address').value = now.url;
  if (now.fixed) $('said').textContent = 'ARTHUR_SERVER_URL is set on this computer and wins over this choice at the next start.';
});
