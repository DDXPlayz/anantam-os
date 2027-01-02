'use strict';
const at = new URLSearchParams(location.search).get('at');
if (at) {
  document.getElementById('title').textContent = 'Arthur is out of reach';
  document.getElementById('why').textContent = `Arthur runs at ${at}. Check that computer is on and awake, and that Tailscale is connected here and there. ` +
    'Nothing is lost: this page opens by itself when it answers.';
}
