(() => {
    const sidebar = document.querySelector('.sidebar');
    if (!sidebar) return;

    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'sidebar-toggle';
    const navigation = sidebar.querySelector('nav');
    if (navigation) {
        navigation.id = 'admin-navigation';
        toggle.setAttribute('aria-controls', navigation.id);
    }
    sidebar.appendChild(toggle);

    sidebar.querySelectorAll('.nav-link').forEach((link) => {
        const label = link.textContent.trim().replace(/\s+/g, ' ');
        link.title = label;
        link.setAttribute('aria-label', label);
    });
    const logoutLink = sidebar.querySelector('.logout-link');
    if (logoutLink) logoutLink.setAttribute('aria-label', 'Đăng xuất');

    const desktop = window.matchMedia('(min-width: 701px)');
    const storageKey = 'vehicle-management-sidebar-collapsed';

    function updateToggle() {
        const expanded = desktop.matches
            ? !document.body.classList.contains('sidebar-collapsed')
            : document.body.classList.contains('sidebar-mobile-open');
        toggle.setAttribute('aria-expanded', String(expanded));
        toggle.setAttribute(
            'aria-label',
            desktop.matches
                ? (expanded ? 'Thu gọn thanh điều hướng' : 'Mở rộng thanh điều hướng')
                : (expanded ? 'Đóng thanh điều hướng' : 'Mở thanh điều hướng'),
        );
        toggle.title = toggle.getAttribute('aria-label');
        toggle.textContent = desktop.matches
            ? (expanded ? '‹' : '›')
            : (expanded ? '×' : '☰');
    }

    function applyViewportMode() {
        if (desktop.matches) {
            document.body.classList.remove('sidebar-mobile-open');
            document.body.classList.toggle(
                'sidebar-collapsed',
                localStorage.getItem(storageKey) === 'true',
            );
        } else {
            document.body.classList.remove('sidebar-collapsed');
            document.body.classList.remove('sidebar-mobile-open');
        }
        updateToggle();
    }

    toggle.addEventListener('click', () => {
        if (desktop.matches) {
            const collapsed = !document.body.classList.contains('sidebar-collapsed');
            document.body.classList.toggle('sidebar-collapsed', collapsed);
            localStorage.setItem(storageKey, String(collapsed));
        } else {
            document.body.classList.toggle('sidebar-mobile-open');
        }
        updateToggle();
    });

    if (desktop.addEventListener) {
        desktop.addEventListener('change', applyViewportMode);
    } else {
        desktop.addListener(applyViewportMode);
    }
    applyViewportMode();
})();
