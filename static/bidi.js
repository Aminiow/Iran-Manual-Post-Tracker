
(() => {
    'use strict';

    const selector = [
        'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'label', 'td', 'th', 'li', 'a', 'button',
        'summary', 'small', 'strong', 'b', 'em',
        'dd', 'dt', 'legend', 'option',
        '.alert', '.cap', '.ttl', '.nm', '.ds',
        '.kv dd', '.kv dt', '.foot',
        'input:not([type=password]):not([type=email]):not([type=url]):not([type=tel])',
        'textarea'
    ].join(',');

    function apply(root) {
        if (!root || root.nodeType !== 1) return;

        if (root.matches(selector)) {
            if (!root.closest('.ltr, .log, pre, code')) {
                root.setAttribute('dir', 'auto');
            }
        }

        root.querySelectorAll(selector).forEach(el => {
            if (!el.closest('.ltr, .log, pre, code')) {
                el.setAttribute('dir', 'auto');
            }
        });
    }

    function start() {
        apply(document.documentElement);

        const observer = new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    apply(node);
                }
            }
        });

        observer.observe(document.body, {
            childList: true,
            subtree: true
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start, {once:true});
    } else {
        start();
    }
})();
