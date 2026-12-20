(() => {
    "use strict";

    const selector = ".listing-filters .options-accordion[id]";
    const initialized = new WeakSet();

    /**
     * Read the section IDs saved in this browser.
     * Blocked storage or invalid data falls back to the accordion’s default order.
     */
    function savedOrder(key) {
        try {
            const order = JSON.parse(localStorage.getItem(key));
            return Array.isArray(order) ? order : [];
        } catch {
            return [];
        }
    }

    /**
     * Move the existing accordion nodes so expanded sections and filter inputs retain their state.
     * The DOM order also determines the sequence for keyboard and screen reader navigation.
     */
    function place(accordion, item, before) {
        if (item === before || item.nextElementSibling === before) return;
        if (accordion.moveBefore) {
            accordion.moveBefore(item, before);
        } else {
            accordion.insertBefore(item, before);
        }
    }

    /**
     * Attach a separate grip to each accordion heading. The title keeps its existing toggle,
     * and the grip provides both pointer dragging and keyboard-operable move commands.
     */
    function setup(accordion) {
        const defaults = [...accordion.children];
        if (!defaults.length || defaults.some(item => !item.id || !item.querySelector(".accordion-button"))) return;
        initialized.add(accordion);
        const key = "larentals:filter-order:" + accordion.id;
        const byId = new Map(defaults.map(item => [item.id, item]));
        const restored = savedOrder(key).map(id => byId.get(id)).filter(Boolean);
        const order = [...new Set([...restored, ...defaults])];
        if (order.some((item, index) => item !== defaults[index])) {
            order.forEach(item => place(accordion, item, null));
        }

        let closeMenu;
        const status = document.createElement("span");
        status.className = "visually-hidden";
        status.setAttribute("role", "status");
        const reset = document.createElement("button");
        reset.type = "button";
        reset.className = "filter-order-reset";
        reset.textContent = "Reset filter order";
        const updateReset = () => {
            reset.disabled = defaults.every((item, index) => accordion.children[index] === item);
        };
        accordion.previousElementSibling.append(reset);
        accordion.after(status);
        updateReset();

        const save = () => {
            updateReset();
            try {
                localStorage.setItem(key, JSON.stringify([...accordion.children].map(item => item.id)));
            } catch {
                // Keep reordering available for this visit when storage is blocked.
            }
        };

        reset.addEventListener("click", () => {
            defaults.forEach(section => place(accordion, section, null));
            save();
            status.textContent = "Default filter order restored";
            defaults[0].querySelector(".filter-order-grip").focus();
        });

        defaults.forEach(item => {
            const title = item.querySelector(".accordion-button").textContent.trim();
            const grip = document.createElement("button");
            grip.type = "button";
            grip.className = "filter-order-grip";
            grip.setAttribute("aria-label", "Reorder " + title);
            grip.setAttribute("aria-expanded", "false");
            grip.innerHTML = '<i class="fas fa-grip-vertical" aria-hidden="true"></i>';

            const menu = document.createElement("div");
            menu.className = "filter-order-actions";
            menu.id = item.id + "-order-actions";
            menu.hidden = true;
            grip.setAttribute("aria-controls", menu.id);

            const close = () => {
                menu.hidden = true;
                grip.setAttribute("aria-expanded", "false");
                closeMenu = undefined;
            };

            const move = before => {
                place(accordion, item, before);
                save();
                status.textContent = title + " moved to position " + ([...accordion.children].indexOf(item) + 1);
                grip.focus({ preventScroll: true });
            };

            const button = (label, action) => {
                const control = document.createElement("button");
                control.type = "button";
                control.textContent = label;
                control.addEventListener("click", () => {
                    close();
                    action();
                });
                menu.append(control);
                return control;
            };
            const up = button("Move up", () => move(item.previousElementSibling));
            const down = button("Move down", () => move(item.nextElementSibling.nextElementSibling));
            let start;
            let dragged = false;
            let target;
            let preview;
            let dropHint;
            grip.addEventListener("pointerdown", event => {
                if (!event.isPrimary || event.button !== 0) return;
                start = event.clientY;
                dragged = false;
                grip.setPointerCapture(event.pointerId);
            });
            grip.addEventListener("pointermove", event => {
                if (start === undefined || !grip.hasPointerCapture(event.pointerId)) return;
                if (!dragged && Math.abs(event.clientY - start) < 8) return;
                if (!dragged) {
                    dragged = true;
                    closeMenu?.();
                    item.classList.add("filter-order-picked-up");
                    preview = document.createElement("div");
                    preview.className = "filter-order-preview";
                    preview.setAttribute("aria-hidden", "true");
                    dropHint = document.createElement("span");
                    dropHint.className = "filter-order-drop-hint";
                    preview.append(title, dropHint);
                    document.body.append(preview);
                }
                preview.style.left = Math.max(8, Math.min(
                    event.clientX + 12,
                    window.innerWidth - preview.offsetWidth - 8,
                )) + "px";
                preview.style.top = Math.max(8, event.clientY - preview.offsetHeight - 10) + "px";
                target?.classList.remove("filter-order-before", "filter-order-after");
                target = document.elementFromPoint(event.clientX, event.clientY)?.closest(".accordion-item");
                if (target?.parentElement !== accordion || target === item) {
                    target = undefined;
                    dropHint.textContent = "";
                    return;
                }
                const after = [...accordion.children].indexOf(target) > [...accordion.children].indexOf(item);
                target.classList.add(after ? "filter-order-after" : "filter-order-before");
                const targetTitle = target.querySelector(".accordion-button").textContent.trim();
                dropHint.textContent = (after ? "Drop after " : "Drop before ") + targetTitle;
            });
            grip.addEventListener("pointerup", event => {
                if (!grip.hasPointerCapture(event.pointerId) || !target) return;
                const before = target.classList.contains("filter-order-after") ? target.nextElementSibling : target;
                move(before);
            });
            grip.addEventListener("lostpointercapture", () => {
                target?.classList.remove("filter-order-before", "filter-order-after");
                item.classList.remove("filter-order-picked-up");
                preview?.remove();
                preview = undefined;
                target = undefined;
                start = undefined;
            });
            grip.addEventListener("click", event => {
                if (dragged && event.detail) return;
                if (!menu.hidden) {
                    close();
                    return;
                }
                closeMenu?.();
                closeMenu = close;
                up.disabled = !item.previousElementSibling;
                down.disabled = !item.nextElementSibling;
                menu.hidden = false;
                grip.setAttribute("aria-expanded", "true");
                (up.disabled ? down : up).focus();
            });
            item.querySelector(".accordion-header").after(menu);
            item.prepend(grip);
            menu.addEventListener("keydown", event => {
                if (event.key === "Escape") {
                    event.stopPropagation();
                    close();
                    grip.focus();
                }
            });
        });

        accordion.addEventListener("focusout", event => {
            if (!event.relatedTarget?.closest(".filter-order-actions, .filter-order-grip")) closeMenu?.();
        });
    }

    // Dash mounts the accordion after the assets load and can replace it during navigation.
    new MutationObserver(() => {
        document.querySelectorAll(selector).forEach(accordion => {
            if (!initialized.has(accordion)) setup(accordion);
        });
    }).observe(document.documentElement, { childList: true, subtree: true });
})();
