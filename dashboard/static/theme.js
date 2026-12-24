// Theme before first paint: a stored choice wins, otherwise the OS setting, followed live. Dispatches
// `groovemap:themechange` on document so the charts redraw in the new palette.
// A static file, not an inline script, so the CSP needs no 'unsafe-inline' for scripts.
(function () {
    var KEY = 'groovemap-theme', COLORS = { dark: '#0e0d0b', light: '#eeeae3' };
    var root = document.documentElement, query = window.matchMedia('(prefers-color-scheme: light)');
    function stored() {
        try { var value = window.localStorage.getItem(KEY); return value === 'light' || value === 'dark' ? value : null; } catch (e) { return null; }
    }
    function system() { return query.matches ? 'light' : 'dark'; }
    function apply(theme) {
        root.setAttribute('data-theme', theme);
        root.classList.toggle('dark', theme === 'dark');
        root.style.colorScheme = theme;
        document.querySelectorAll('meta[name="theme-color"]').forEach(function (meta) {
            meta.removeAttribute('media');
            meta.setAttribute('content', COLORS[theme]);
        });
        document.dispatchEvent(new CustomEvent('groovemap:themechange', { detail: { theme: theme } }));
    }
    window.GrooveMapTheme = {
        get: function () { return root.getAttribute('data-theme'); },
        set: function (theme) {
            try { window.localStorage.setItem(KEY, theme); } catch (e) { /* the choice still applies to this page */ }
            apply(theme);
        },
        toggle: function () { this.set(this.get() === 'dark' ? 'light' : 'dark'); },
    };
    apply(stored() || system());
    query.addEventListener('change', function () { if (!stored()) apply(system()); });
})();
