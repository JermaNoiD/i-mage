/* Runs before first paint: skip the loading screen if this visit already saw it. */
(function () {
  var d = document.documentElement;
  d.classList.add('js');
  try {
    if (d.getAttribute('data-intro-once') !== 'always' && sessionStorage.getItem('i-mage-intro') === '1') {
      d.classList.add('no-intro');
    }
  } catch (e) { /* storage blocked: show it */ }
})();
