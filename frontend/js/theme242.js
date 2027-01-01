// Apply a local visual preference before paint. No ledger or account information.
(() => {
  const key = 'wb_appearance';
  const dark = window.matchMedia('(prefers-color-scheme: dark)');
  const colors = { paper: '#f5f4ef', dusk: '#191e23', blue: '#0b111e' };
  let choice = 'dusk';
  try {
    const stored = localStorage.getItem(key);
    if (stored === 'auto' || Object.hasOwn(colors, stored)) choice = stored;
  } catch (_) {
    /* Session-only when storage is unavailable. */
  }
  function apply() {
    const theme = choice === 'auto' ? (dark.matches ? 'dusk' : 'paper') : choice;
    document.documentElement.dataset.theme = theme;
    document.getElementById('payoffCanvas')?.dispatchEvent(new Event('themechange'));
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', colors[theme]);
  }
  apply();
  dark.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    const picker = document.getElementById('appearance');
    picker.value = choice;
    picker.addEventListener('change', () => {
      choice = picker.value;
      apply();
      try {
        localStorage.setItem(key, choice);
      } catch (_) {}
    });
  });
})();
