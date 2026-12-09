(() => {
    const tableLayout = document.querySelector('.table-layout');
    const panelHost = document.getElementById('vehicle-detail-panel');
    if (!tableLayout || !panelHost) return;

    const setActiveTab = (panel, selectedTab) => {
        panel.querySelectorAll('[data-detail-tab]').forEach((tab) => {
            const active = tab === selectedTab;
            tab.classList.toggle('active', active);
            tab.setAttribute('aria-selected', String(active));
        });
        panel.querySelectorAll('[data-detail-section]').forEach((section) => {
            section.hidden = section.dataset.detailSection !== selectedTab.dataset.detailTab;
        });
    };

    document.addEventListener('click', async (event) => {
        const closeButton = event.target.closest('.detail-close');
        if (closeButton) {
            panelHost.replaceChildren();
            tableLayout.classList.remove('has-detail');
            return;
        }

        const tab = event.target.closest('[data-detail-tab]');
        if (tab) {
            const panel = tab.closest('.detail-panel');
            if (panel) setActiveTab(panel, tab);
            return;
        }

        const printButton = event.target.closest('[data-print-vehicle]');
        if (printButton) {
            window.print();
            return;
        }

        const viewButton = event.target.closest('.view-vehicle');
        if (!viewButton) return;

        viewButton.disabled = true;
        viewButton.setAttribute('aria-busy', 'true');
        try {
            const response = await fetch(viewButton.dataset.detailUrl, {
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const markup = await response.text();
            const documentFragment = new DOMParser().parseFromString(markup, 'text/html');
            const panel = documentFragment.querySelector('.detail-panel');
            if (!panel) throw new Error('Phản hồi không có bảng chi tiết phương tiện.');
            panelHost.replaceChildren(panel);
            tableLayout.classList.add('has-detail');
            panel.querySelector('[data-detail-tab="info"]')?.focus();
        } catch (error) {
            panelHost.innerHTML = '<div class="detail-load-error" role="alert">Không tải được hồ sơ phương tiện. Vui lòng thử lại.</div>';
            tableLayout.classList.add('has-detail');
            console.error('Không thể tải chi tiết phương tiện:', error);
        } finally {
            viewButton.disabled = false;
            viewButton.removeAttribute('aria-busy');
        }
    });
})();
