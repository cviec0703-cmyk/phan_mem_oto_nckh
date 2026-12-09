(() => {
    const storageKey = 'vehicle-management-theme';
    const root = document.documentElement;
    let theme = 'light';

    try {
        theme = window.localStorage.getItem(storageKey) === 'dark' ? 'dark' : 'light';
    } catch (error) {
        console.warn('Could not read the saved theme preference.', error);
    }

    root.dataset.theme = theme;

    function initializeThemeControls() {
        let button = document.querySelector('[data-theme-toggle]');
        if (!button) {
            const actions = document.querySelector('.top-actions');
            button = document.createElement('button');
            button.type = 'button';
            button.className = `theme-toggle${actions ? '' : ' theme-toggle-floating'}`;
            button.setAttribute('data-theme-toggle', '');
            button.setAttribute('aria-label', 'Chuyển giao diện');
            button.innerHTML = (
                '<svg class="theme-icon theme-icon-moon" viewBox="0 0 24 24" aria-hidden="true">'
                + '<path d="M20.2 15.1A8.5 8.5 0 0 1 8.9 3.8 8.5 8.5 0 1 0 20.2 15.1Z"/>'
                + '</svg><svg class="theme-icon theme-icon-sun" viewBox="0 0 24 24" aria-hidden="true">'
                + '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/>'
                + '</svg>'
            );
            if (actions) {
                actions.prepend(button);
            } else {
                document.body.append(button);
            }
        }
        if (!button) {
            return;
        }
        const applyTheme = (nextTheme) => {
            root.dataset.theme = nextTheme;
            const nextLabel = nextTheme === 'dark'
                ? 'Chuyển sang giao diện sáng'
                : 'Chuyển sang giao diện tối';
            button.setAttribute('aria-label', nextLabel);
            button.setAttribute('title', nextLabel);
            button.setAttribute('aria-pressed', String(nextTheme === 'dark'));
        };

        applyTheme(theme);
        button.addEventListener('click', () => {
            theme = root.dataset.theme === 'dark' ? 'light' : 'dark';
            applyTheme(theme);
            try {
                window.localStorage.setItem(storageKey, theme);
            } catch (error) {
                console.warn('Could not save the theme preference.', error);
            }
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeThemeControls, { once: true });
    } else {
        initializeThemeControls();
    }
})();
