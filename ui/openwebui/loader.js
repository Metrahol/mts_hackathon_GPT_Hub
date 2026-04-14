(() => {
  const HERO_ID        = "gpthub-custom-hero";
  const STYLE_ID       = "gpthub-custom-hero-style";
  const DR_TOGGLE_ID   = "gpthub-dr-toggle";
  const HERO_TITLE     = "Чем я могу помочь?";

  // ─── Сценарии для чипов-быстрых действий ────────────────────────────────────
  const scenarios = {
    image: {
      label: "Создать изображение",
      icon: "image",
      prompt: "Сгенерируй изображение",
      variants: [
        "Сгенерируй изображение для презентации",
        "Сгенерируй изображение для поста",
        "Сгенерируй изображение в минималистичном стиле"
      ]
    },
    idea: {
      label: "Придумай",
      icon: "idea",
      prompt: "Помоги придумать идею",
      variants: [
        "Помоги придумать идею для проекта",
        "Помоги придумать тему презентации",
        "Помоги придумать креативный слоган"
      ]
    },
    advice: {
      label: "Получить совет",
      icon: "advice",
      prompt: "Дай совет",
      variants: [
        "Дай совет по структуре презентации",
        "Дай совет по тому, как улучшить текст",
        "Дай совет по следующему шагу в проекте"
      ]
    },
    code: {
      label: "Написать код",
      icon: "code",
      prompt: "Помоги с кодом",
      variants: [
        "Напиши Python-скрипт",
        "Объясни ошибку в коде",
        "Сделай SQL-запрос"
      ]
    }
  };

  let suppressHeroUntilChatStarts = false;
  let deepResearchMode = false;

  // ─── Anime.js v4 — загружаем асинхронно из CDN ──────────────────────────────
  // Progressive enhancement: если CDN недоступен, всё работает через CSS-переходы.
  // Используем esm.sh — он раздаёт любой npm-пакет как ESM без бандлера.
  let _anime = null;
  (async () => {
    try {
      _anime = await import("https://cdn.jsdelivr.net/npm/animejs@4/dist/modules/index.js");
    } catch (_) {
      // CDN недоступен или браузер не поддерживает dynamic import — не страшно
    }
  })();

  // ─── Стили ──────────────────────────────────────────────────────────────────
  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;

    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      #chat-pane img[src*="/api/v1/models/model/profile/image?id="],
      #chat-pane .text-3xl.\\@sm\\:text-3xl.line-clamp-1.flex.items-center {
        display: none !important;
      }

      #chat-pane textarea::placeholder,
      #chat-pane input::placeholder {
        color: transparent !important;
      }

      #chat-pane .ProseMirror p[data-placeholder]::before,
      #chat-pane .ProseMirror p.is-editor-empty::before,
      #chat-pane .ProseMirror p.is-empty::before {
        content: none !important;
        display: none !important;
      }

      /* ─── Hero block ──────────────────────────────────────────────────────── */
      #${HERO_ID} {
        --gpthub-title-color: #f5f5f5;
        --gpthub-chip-text: #f3f4f6;
        --gpthub-chip-border: rgba(255,255,255,0.12);
        --gpthub-chip-bg: rgba(255,255,255,0.03);
        --gpthub-chip-hover-bg: rgba(255,255,255,0.08);
        --gpthub-chip-hover-border: rgba(255,255,255,0.22);
        --gpthub-chip-active-bg: rgba(59,130,246,0.16);
        --gpthub-chip-active-border: rgba(96,165,250,0.42);
        --gpthub-chip-shadow: none;
        width: 100%;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 12px;
        margin-top: 10px;
        margin-bottom: 14px;
        opacity: 0;
        transform: translateY(8px) scale(0.995);
        filter: blur(0.5px);
        transition:
          opacity 240ms cubic-bezier(.22, 1, .36, 1),
          transform 240ms cubic-bezier(.22, 1, .36, 1),
          filter 240ms cubic-bezier(.22, 1, .36, 1);
        will-change: opacity, transform, filter;
      }

      html.light #${HERO_ID} {
        --gpthub-title-color: #101828;
        --gpthub-chip-text: #182230;
        --gpthub-chip-border: rgba(15, 23, 42, 0.12);
        --gpthub-chip-bg: rgba(255, 255, 255, 0.86);
        --gpthub-chip-hover-bg: rgba(255, 255, 255, 0.98);
        --gpthub-chip-hover-border: rgba(59, 130, 246, 0.24);
        --gpthub-chip-active-bg: rgba(59, 130, 246, 0.10);
        --gpthub-chip-active-border: rgba(59, 130, 246, 0.26);
        --gpthub-chip-shadow:
          0 1px 2px rgba(16, 24, 40, 0.05),
          0 12px 24px rgba(16, 24, 40, 0.04);
      }

      html.dark #${HERO_ID} {
        --gpthub-title-color: #f5f5f5;
        --gpthub-chip-text: #f3f4f6;
        --gpthub-chip-border: rgba(255,255,255,0.12);
        --gpthub-chip-bg: rgba(255,255,255,0.03);
        --gpthub-chip-hover-bg: rgba(255,255,255,0.08);
        --gpthub-chip-hover-border: rgba(255,255,255,0.22);
        --gpthub-chip-active-bg: rgba(59,130,246,0.16);
        --gpthub-chip-active-border: rgba(96,165,250,0.42);
        --gpthub-chip-shadow: none;
      }

      #${HERO_ID}.is-visible {
        opacity: 1;
        transform: translateY(0) scale(1);
        filter: blur(0);
      }

      #${HERO_ID}.is-hiding {
        opacity: 0;
        transform: translateY(-10px) scale(0.985);
        filter: blur(1px);
        pointer-events: none;
      }

      #${HERO_ID} .gpthub-hero-title {
        font-size: 38px;
        line-height: 1.1;
        font-weight: 700;
        letter-spacing: -0.03em;
        color: var(--gpthub-title-color);
        text-align: center;
      }

      #${HERO_ID} .gpthub-chip-row,
      #${HERO_ID} .gpthub-sub-row {
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        gap: 10px;
        width: 100%;
        max-width: 820px;
      }

      #${HERO_ID} .gpthub-chip,
      #${HERO_ID} .gpthub-subchip {
        border: 1px solid var(--gpthub-chip-border);
        background: var(--gpthub-chip-bg);
        color: var(--gpthub-chip-text);
        box-shadow: var(--gpthub-chip-shadow);
        backdrop-filter: blur(8px);
        border-radius: 999px;
        padding: 12px 18px;
        cursor: pointer;
        transition: all 140ms ease;
        font-size: 14px;
        line-height: 1;
        white-space: nowrap;
        display: inline-flex;
        align-items: center;
        gap: 10px;
      }

      #${HERO_ID} .gpthub-chip:hover,
      #${HERO_ID} .gpthub-subchip:hover {
        background: var(--gpthub-chip-hover-bg);
        border-color: var(--gpthub-chip-hover-border);
        transform: translateY(-1px);
      }

      #${HERO_ID} .gpthub-chip.is-active {
        background: var(--gpthub-chip-active-bg);
        border-color: var(--gpthub-chip-active-border);
      }

      #${HERO_ID} .gpthub-sub-row {
        min-height: 46px;
      }

      #${HERO_ID} .gpthub-icon {
        width: 18px;
        height: 18px;
        display: inline-block;
        flex: 0 0 auto;
      }

      #${HERO_ID} .gpthub-icon svg {
        width: 18px;
        height: 18px;
        display: block;
        fill: none;
        stroke-width: 1.8;
        stroke-linecap: round;
        stroke-linejoin: round;
      }

      #${HERO_ID} .gpthub-icon.research svg { stroke: #22d3ee; }
      #${HERO_ID} .gpthub-icon.image svg    { stroke: #7bd88f; }
      #${HERO_ID} .gpthub-icon.idea svg     { stroke: #f5c451; }
      #${HERO_ID} .gpthub-icon.advice svg   { stroke: #7db7ff; }
      #${HERO_ID} .gpthub-icon.code svg     { stroke: #9c7bff; }

      /* ─── Deep Research menu item (внутри дропдауна кнопки «+») ────────────── */
      [data-gpthub-dr-item]:hover {
        background: rgba(255,255,255,0.06) !important;
      }

      /* ─── Redesign: dark bg, gradient title, glass chips & input ─────────── */
      body { background: #07070f !important; }

      .gpthub-hero-title {
        background: linear-gradient(135deg, #e0e7ff 0%, #a5b4fc 25%, #67e8f9 55%, #f0abfc 80%, #e0e7ff 100%) !important;
        background-size: 300% 300% !important;
        -webkit-background-clip: text !important;
        -webkit-text-fill-color: transparent !important;
        background-clip: text !important;
        animation: gpthub-gradient 7s ease infinite !important;
      }

      @keyframes gpthub-gradient {
        0%   { background-position: 0% 50%; }
        50%  { background-position: 100% 50%; }
        100% { background-position: 0% 50%; }
      }

      #${HERO_ID} .gpthub-chip {
        background: rgba(255,255,255,0.04) !important;
        backdrop-filter: blur(12px) !important;
        -webkit-backdrop-filter: blur(12px) !important;
        border: 1px solid rgba(255,255,255,0.10) !important;
        color: rgba(255,255,255,0.75) !important;
        transition: all 200ms ease !important;
      }

      #${HERO_ID} .gpthub-chip:hover {
        background: rgba(165,180,252,0.12) !important;
        border-color: rgba(165,180,252,0.35) !important;
        color: #e0e7ff !important;
        box-shadow: 0 0 18px rgba(165,180,252,0.20) !important;
        transform: translateY(-1px) !important;
      }

      #chat-pane form {
        background: transparent !important;
        border: none !important;
        box-shadow: none !important;
      }

      #chat-pane form > div {
        background: rgba(255,255,255,0.04) !important;
        backdrop-filter: blur(20px) !important;
        -webkit-backdrop-filter: blur(20px) !important;
        border: 1px solid rgba(255,255,255,0.10) !important;
        border-radius: 18px !important;
        transition: box-shadow 300ms ease, border-color 300ms ease !important;
      }

      #chat-pane form > div:focus-within {
        border-color: rgba(139,92,246,0.45) !important;
        box-shadow: 0 0 0 3px rgba(139,92,246,0.15), 0 8px 32px rgba(0,0,0,0.40) !important;
      }

      /* убираем горизонтальную линию-разделитель под инпутом */
      #chat-pane form,
      #chat-pane form ~ *,
      #chat-pane > div > div > div:has(form),
      #chat-pane > div > div:has(form) {
        border-top: none !important;
        border-bottom: none !important;
      }

      /* пустой div.mb-1 под формой — рисует лишнюю линию */
      #chat-pane form + .mb-1,
      #chat-pane .mb-1:empty {
        display: none !important;
      }
    `;
    document.head.appendChild(style);
  }

  // ─── Иконки ─────────────────────────────────────────────────────────────────
  function getIconMarkup(name) {
    const icons = {
      research: '<span class="gpthub-icon research" aria-hidden="true"><svg viewBox="0 0 24 24"><circle cx="10.5" cy="10.5" r="6"/><path d="M15 15 19.5 19.5"/><path d="M10.5 7.5v6M7.5 10.5h6"/></svg></span>',
      image:    '<span class="gpthub-icon image" aria-hidden="true"><svg viewBox="0 0 24 24"><rect x="3.5" y="5.5" width="17" height="13" rx="2.5"></rect><circle cx="9" cy="10" r="1.6"></circle><path d="M6.5 16l4.5-4.5 3 3 3.5-3.5 2 2"></path></svg></span>',
      idea:     '<span class="gpthub-icon idea" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M9 18h6"></path><path d="M10 21h4"></path><path d="M8.6 14.2C7.6 13.3 7 12 7 10.5a5 5 0 1 1 10 0c0 1.5-.6 2.8-1.6 3.7-.7.6-1.2 1.4-1.4 2.3h-4c-.2-.9-.7-1.7-1.4-2.3z"></path></svg></span>',
      advice:   '<span class="gpthub-icon advice" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M4.5 9.5 12 5l7.5 4.5L12 14z"></path><path d="M7.5 11.4V15c0 1.8 2.2 3.5 4.5 3.5s4.5-1.7 4.5-3.5v-3.6"></path></svg></span>',
      code:     '<span class="gpthub-icon code" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M8.5 8.5 5 12l3.5 3.5"></path><path d="M15.5 8.5 19 12l-3.5 3.5"></path><path d="M13.5 6.5 10.5 17.5"></path></svg></span>'
    };
    return icons[name] || "";
  }

  // ─── Утилиты: инпут ─────────────────────────────────────────────────────────
  function getInputElement() {
    return (
      document.querySelector("#chat-pane textarea") ||
      document.querySelector('#chat-pane [contenteditable="true"]') ||
      document.querySelector('#chat-pane input[type="text"]')
    );
  }

  function setInputValue(value) {
    const input = getInputElement();
    if (!input) return;

    if (input instanceof HTMLTextAreaElement || input instanceof HTMLInputElement) {
      input.focus();
      input.value = value;
      input.dispatchEvent(new Event("input",  { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }

    if (input instanceof HTMLElement && input.getAttribute("contenteditable") === "true") {
      input.focus();
      input.textContent = value;
      input.dispatchEvent(new Event("input",  { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  function hideNativeInputPrompt() {
    const input = getInputElement();
    if (input instanceof HTMLTextAreaElement || input instanceof HTMLInputElement) {
      input.placeholder = "";
      input.setAttribute("placeholder", "");
    }

    if (input instanceof HTMLElement) {
      input.setAttribute("placeholder", "");
      input.removeAttribute("data-placeholder");
      if (input.dataset) input.dataset.placeholder = "";
    }

    document.querySelectorAll('#chat-pane .ProseMirror p[data-placeholder]').forEach((node) => {
      node.removeAttribute("data-placeholder");
      node.classList.remove("is-empty", "is-editor-empty");
    });
  }

  // ─── Утилиты: навигация ─────────────────────────────────────────────────────
  function getChatKey() {
    const match = window.location.pathname.match(/\/c\/([^/]+)/);
    return match ? match[1] : "new-chat";
  }

  function isEmptyNewChat() {
    return !/\/c\/[^/]+/.test(window.location.pathname);
  }

  // ─── Hero: построение ───────────────────────────────────────────────────────
  function buildSubchips(hero, key) {
    const subRow = hero.querySelector(".gpthub-sub-row");
    if (!subRow) return;
    subRow.innerHTML = "";

    const scenario = scenarios[key];
    if (!scenario) return;

    const buttons = [];
    scenario.variants.forEach((variant) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "gpthub-subchip";
      btn.innerHTML = `${getIconMarkup(scenario.icon)}<span>${variant}</span>`;
      btn.addEventListener("click", () => setInputValue(variant));
      subRow.appendChild(btn);
      buttons.push(btn);
    });

    // Anime.js: стаггер-вход сабчипов (каждый с задержкой 40ms)
    if (_anime && buttons.length) {
      buttons.forEach(b => {
        b.style.opacity = "0";
        b.style.transform = "translateY(5px)";
      });
      _anime.animate(buttons, {
        opacity:    [0, 1],
        translateY: [5, 0],
        duration: 200,
        delay: _anime.stagger(40),
        ease: "out(2)",
      });
    }
  }

  function setActiveChip(hero, activeKey) {
    hero.querySelectorAll(".gpthub-chip").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.key === activeKey);
    });
  }

  function createHero() {
    const root = document.createElement("div");
    root.id = HERO_ID;
    root.dataset.chatKey = getChatKey();

    const title = document.createElement("div");
    title.className = "gpthub-hero-title";
    title.textContent = HERO_TITLE;

    const chipRow = document.createElement("div");
    chipRow.className = "gpthub-chip-row";

    Object.entries(scenarios).forEach(([key, item]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "gpthub-chip";
      btn.dataset.key = key;
      btn.innerHTML = `${getIconMarkup(item.icon)}<span>${item.label}</span>`;
      btn.addEventListener("click", () => {
        setActiveChip(root, key);
        setInputValue(item.prompt);
        buildSubchips(root, key);
      });
      chipRow.appendChild(btn);
    });

    const subRow = document.createElement("div");
    subRow.className = "gpthub-sub-row";

    root.appendChild(title);
    root.appendChild(chipRow);
    root.appendChild(subRow);
    return root;
  }

  function showHeroAnimated(hero) {
    if (_anime) {
      // Anime.js: заголовок + стаггер-вход чипов
      // Hero-обёртка появляется через CSS-класс is-visible (не трогаем),
      // поверх этого анимируем дочерние элементы по отдельности.
      const title = hero.querySelector(".gpthub-hero-title");
      const chips = Array.from(hero.querySelectorAll(".gpthub-chip"));

      if (title) {
        title.style.opacity = "0";
        title.style.transform = "translateY(6px)";
      }
      chips.forEach(c => {
        c.style.opacity = "0";
        c.style.transform = "translateY(8px)";
      });

      // Запускаем CSS-переход hero (общий фон / blur)
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          if (!hero.isConnected) return;
          hero.classList.add("is-visible");

          // Заголовок
          if (title) {
            _anime.animate(title, {
              opacity:    [0, 1],
              translateY: [6, 0],
              duration: 260,
              delay: 40,
              ease: "out(3)",
            });
          }

          // Чипы — каждый с задержкой 60ms
          if (chips.length) {
            _anime.animate(chips, {
              opacity:    [0, 1],
              translateY: [8, 0],
              duration: 240,
              delay: _anime.stagger(60, { start: 100 }),
              ease: "out(2.5)",
            });
          }
        });
      });
    } else {
      // CSS-переход (fallback когда anime.js не загружен)
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          if (hero.isConnected) hero.classList.add("is-visible");
        });
      });
    }
  }

  function removeHeroAnimated() {
    const hero = document.getElementById(HERO_ID);
    if (!hero || hero.dataset.hiding === "1") return;
    hero.dataset.hiding = "1";

    requestAnimationFrame(() => {
      if (!hero.isConnected) return;
      hero.classList.remove("is-visible");
      hero.classList.add("is-hiding");
      setTimeout(() => {
        if (hero.isConnected) hero.remove();
      }, 260);
    });
  }

  const removeHeroImmediately = removeHeroAnimated;

  // ─── Deep Research: состояние тоггла ────────────────────────────────────────
  function isDRModeOn() {
    return deepResearchMode === true;
  }

  function setDRMode(on) {
    deepResearchMode = on === true;
    updateDRToggleUI();
  }

  function updateDRToggleUI() {
    const on = isDRModeOn();
    document.querySelectorAll("[data-gpthub-dr-item]").forEach((item) => {
      const badge = item.querySelector(".gpthub-dr-badge");
      if (badge) badge.textContent = on ? "ON" : "OFF";
      badge && (badge.style.color = on ? "rgb(34,211,238)" : "rgba(255,255,255,0.35)");
      item.style.color = on ? "rgb(34,211,238)" : "";
    });
  }

  /**
   * Раньше режим Deep Research дописывал служебный префикс в видимый текст.
   * Теперь мы не трогаем инпут вообще: режим уходит в metadata запроса.
   */
  function injectDRPrefix() {
    return;
  }

  function installDRFetchPatch() {
    if (window.__gpthubDRFetchPatched) return;
    window.__gpthubDRFetchPatched = true;

    const originalFetch = window.fetch.bind(window);

    async function withDeepResearchMetadata(input, init) {
      const request = input instanceof Request ? input : null;
      const initialBody =
        typeof init?.body === "string"
          ? init.body
          : request
            ? await request.clone().text()
            : null;

      if (!initialBody) {
        return { input, init };
      }

      try {
        const payload = JSON.parse(initialBody);
        payload.metadata = payload.metadata || {};
        payload.metadata.deep_research_mode = true;

        const nextBody = JSON.stringify(payload);

        if (request) {
          const nextRequest = new Request(request, { body: nextBody });
          return { input: nextRequest, init: undefined };
        }

        return {
          input,
          init: {
            ...init,
            body: nextBody,
          },
        };
      } catch (_) {
        return { input, init };
      }
    }

    window.fetch = async (input, init) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof Request
            ? input.url
            : String(input);

      const isChatRequest =
        url.includes("/api/chat/completions") ||
        url.includes("/api/chat/completed");

      if (!isChatRequest || !isDRModeOn()) {
        return originalFetch(input, init);
      }

      const next = await withDeepResearchMetadata(input, init);
      return originalFetch(next.input, next.init);
    };
  }

  // ─── Deep Research: пункт в дропдауне кнопки «+» ───────────────────────────

  function createDRMenuItem() {
    const on = isDRModeOn();
    const item = document.createElement("button");
    item.type = "button";
    item.dataset.gpthubDrItem = "1";
    item.innerHTML = `
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
           stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="10.5" cy="10.5" r="6"/>
        <path d="M15 15 19.5 19.5"/>
        <path d="M10.5 7.5v6M7.5 10.5h6"/>
      </svg>
      <span style="flex:1;text-align:left">Deep research</span>
      <span class="gpthub-dr-badge" style="
        font-size:11px;font-weight:600;letter-spacing:.04em;
        color:${on ? "rgb(34,211,238)" : "rgba(255,255,255,0.35)"};
      ">${on ? "ON" : "OFF"}</span>
    `;
    item.style.cssText = `
      display:flex;align-items:center;gap:10px;width:100%;
      padding:8px 14px;background:transparent;border:none;
      cursor:pointer;font-size:13.5px;
      color:${on ? "rgb(34,211,238)" : "inherit"};
      transition:background 120ms ease;
    `;
    item.addEventListener("pointerenter", () => {
      item.style.background = "rgba(255,255,255,0.06)";
    });
    item.addEventListener("pointerleave", () => {
      item.style.background = "transparent";
    });
    item.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      setDRMode(!isDRModeOn());
      if (_anime) _anime.animate(item, { scale: [1, 1.08, 1], duration: 280, ease: "out(3)" });
    });
    return item;
  }

  function injectDRIntoMenu(menu) {
    if (!menu) return;

    document.querySelectorAll("[data-gpthub-dr-item]").forEach((node) => {
      if (!menu.contains(node)) node.remove();
    });
    document.querySelectorAll("[data-gpthub-dr-divider]").forEach((node) => {
      if (!menu.contains(node)) node.remove();
    });

    const existingItems = Array.from(menu.querySelectorAll("[data-gpthub-dr-item]"));
    existingItems.slice(1).forEach((node) => node.remove());
    const existingDividers = Array.from(menu.querySelectorAll("[data-gpthub-dr-divider]"));
    existingDividers.slice(1).forEach((node) => node.remove());
    if (existingItems.length) {
      updateDRToggleUI();
      return;
    }

    const divider = document.createElement("div");
    divider.dataset.gpthubDrDivider = "1";
    divider.style.cssText = "height:1px;background:rgba(255,255,255,0.08);margin:4px 0;";

    const item = createDRMenuItem();
    const menuItems = Array.from(menu.querySelectorAll("button, [role='menuitem']"));
    const firstDivider = Array.from(menu.children).find((child) => child instanceof HTMLElement && child.matches("[role='separator'], hr"));

    if (firstDivider) {
      menu.insertBefore(divider, firstDivider);
      menu.insertBefore(item, firstDivider);
      return;
    }

    const insertionAnchor = menuItems.at(-1);
    if (insertionAnchor && insertionAnchor.parentElement === menu) {
      insertionAnchor.insertAdjacentElement("afterend", divider);
      divider.insertAdjacentElement("afterend", item);
      return;
    }

    menu.appendChild(divider);
    menu.appendChild(item);
  }

  function findDRMenuTarget(root) {
    if (!(root instanceof HTMLElement)) return null;

    const buttons = Array.from(root.querySelectorAll("button, [role='menuitem']")).filter((node) => {
      if (!(node instanceof HTMLElement)) return false;
      if (node.dataset.gpthubDrItem === "1") return false;

      const visible = node.offsetParent !== null || getComputedStyle(node).position === "fixed";
      if (!visible) return false;

      return /upload|attach|file|camera|microphone|media|screenshot|image|plus|file(s)?|С„Р°Р№Р»|РєР°РјРµСЂ|РјРёРєСЂРѕС„РѕРЅ|РґРѕР±Р°РІ|РїСЂРёРєСЂРµРї|СЃРєСЂРёРЅС€РѕС‚/i.test(node.textContent || "");
    });

    if (!buttons.length) return null;

    const parentCounts = new Map();
    buttons.forEach((button) => {
      const parent = button.parentElement;
      if (!parent) return;
      parentCounts.set(parent, (parentCounts.get(parent) || 0) + 1);
    });

    const rankedParents = Array.from(parentCounts.entries())
      .sort((a, b) => b[1] - a[1] || a[0].childElementCount - b[0].childElementCount)
      .map(([parent]) => parent);

    return rankedParents[0] || buttons[0].parentElement || null;
  }

  /**
   * Следит за появлением дропдауна кнопки «+» и вставляет туда пункт Deep Research.
   * Срабатывает через MutationObserver — отдельный наблюдатель, чтобы не мешать scheduleBoot.
   */
  function mountDRToggle() {
    if (document.documentElement.dataset.gpthubDrMenuWatch === "true") return;
    document.documentElement.dataset.gpthubDrMenuWatch = "true";

    new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const node of m.addedNodes) {
          if (!(node instanceof HTMLElement)) continue;
          _tryInjectDRInNode(node);
        }
      }
    }).observe(document.body, { childList: true, subtree: true });

    document.addEventListener("pointerdown", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;

      const button = target.closest("button");
      if (!button || !button.closest("#chat-pane")) return;
      if (button.id === "send-message-button") return;

      const label = (button.getAttribute("aria-label") || button.textContent || "").toLowerCase();
      const looksLikePlusTrigger =
        label.includes("attach") ||
        label.includes("upload") ||
        label.includes("добав") ||
        label.includes("прикреп") ||
        label.includes("plus") ||
        button.textContent?.trim() === "+";

      if (!looksLikePlusTrigger) return;

      setTimeout(() => _tryInjectDRInNode(document.body), 0);
      setTimeout(() => _tryInjectDRInNode(document.body), 120);
    }, true);
  }

  function _tryInjectDRInNode(root) {
    // Ищем контейнер, который похож на дропдаун кнопки «+»:
    // содержит кнопки с текстом про файлы/камеру и находится внутри #chat-pane
    const candidates = [root, ...Array.from(root.querySelectorAll ? root.querySelectorAll("*") : [])];
    for (const el of candidates) {
      if (!(el instanceof HTMLElement)) continue;
      const btns = Array.from(el.querySelectorAll("button, [role='menuitem']"));
      if (btns.length < 1) continue;

      const visible = el.offsetParent !== null || getComputedStyle(el).position === "fixed";
      if (!visible) continue;

      const hasFileOpt = btns.some((b) =>
        /upload|файл|file|camera|камер|microphone|микрофон|медиа|media|скриншот|screenshot/i.test(b.textContent || "")
      );
      const hasAttachmentOpt = btns.some((b) =>
        /upload|attach|file|camera|microphone|media|screenshot|image|plus|file(s)?|media/i.test(b.textContent || "")
      );
      if (!hasFileOpt && !hasAttachmentOpt) continue;

      const menuTarget = findDRMenuTarget(el) || el;
      injectDRIntoMenu(menuTarget);
      break;
    }
  }

  // ─── Hero: монтирование ─────────────────────────────────────────────────────
  function mountHero() {
    ensureStyle();

    const chatPane = document.querySelector("#chat-pane");
    if (!chatPane) return;

    if (!isEmptyNewChat()) {
      suppressHeroUntilChatStarts = false;
    }

    const inputBlock =
      chatPane.querySelector(".text-base.font-normal") ||
      chatPane.querySelector("form")?.parentElement;

    if (!inputBlock || !inputBlock.parentElement) return;

    const currentChatKey = getChatKey();
    let hero = document.getElementById(HERO_ID);

    if (!isEmptyNewChat() || suppressHeroUntilChatStarts) {
      if (hero) hero.remove();
      return;
    }

    if (hero && hero.dataset.chatKey !== currentChatKey) {
      hero.remove();
      hero = null;
    }

    if (!hero) {
      hero = createHero();
      inputBlock.parentElement.insertBefore(hero, inputBlock);
      showHeroAnimated(hero);
    }
  }

  function hideDefaultSuggestions() {
    // Native prompt suggestions are disabled via OpenWebUI persistent config.
    return;

    const composerRoot = form.parentElement;
    if (!composerRoot) return;

    const candidates = [
      composerRoot.previousElementSibling,
      composerRoot.parentElement?.previousElementSibling,
      composerRoot.parentElement?.parentElement?.previousElementSibling
    ].filter(Boolean);

    function looksLikeSuggestionBlock(node) {
      if (!(node instanceof HTMLElement)) return false;
      if (node.id === HERO_ID || node.closest(`#${HERO_ID}`)) return false;
      if (node.querySelector(`#${HERO_ID}`)) return false;
      if (node.querySelector("form, textarea, input, [contenteditable='true']")) return false;
      if (node.closest("[role='dialog'], [data-headlessui-state], [data-radix-popper-content-wrapper]")) return false;

      const buttons = Array.from(node.querySelectorAll("button"));
      if (buttons.length < 2) return false;

      const text = (node.textContent || "").trim().toLowerCase();
      const keywords = ["создать изображение", "придумай", "получить совет", "написать код"];
      return keywords.some((keyword) => text.includes(keyword));
    }

    candidates.forEach((node) => {
      if (looksLikeSuggestionBlock(node)) {
        node.style.display = "none";
        node.setAttribute("data-gpthub-hidden-suggestions", "true");
      }
    });
  }

  function hideOpenWebUIVersionFooter() {
    const nodes = document.querySelectorAll("#chat-pane div, #chat-pane span, #chat-pane p");
    nodes.forEach((node) => {
      if (!(node instanceof HTMLElement)) return;
      const text = (node.textContent || "").trim();
      if (!text) return;
      if (/^Open WebUI\s*[·‧•]\s*v\d/i.test(text)) {
        node.style.display = "none";
        node.setAttribute("data-gpthub-hidden-branding", "true");
      }
    });
  }

  // ─── Хуки отправки ──────────────────────────────────────────────────────────
  function attachImmediateHideHooks() {
    if (document.documentElement.dataset.gpthubHeroHooksAttached === "true") return;
    document.documentElement.dataset.gpthubHeroHooksAttached = "true";

    // 1. Submit формы (нативный HTML form submit)
    document.addEventListener("submit", (event) => {
      const form = event.target;
      if (form instanceof HTMLFormElement && form.closest("#chat-pane")) {
        suppressHeroUntilChatStarts = true;
        removeHeroImmediately();
      }
    }, true);

    // 2. Клик по кнопке отправки (pointerdown — раньше click, раньше Svelte)
    //    Здесь же инжектируем DR-префикс, пока Svelte ещё не прочитал инпут.
    //    ВАЖНО: НЕ ловим button:has(svg) — это слишком широко и захватывает
    //    кнопку «Режим голоса» (тоже SVG внутри формы).
    document.addEventListener("pointerdown", (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;

      const sendBtn = target.closest("#send-message-button");
      if (sendBtn) {
        injectDRPrefix(); // перед тем как Svelte прочитает значение
        suppressHeroUntilChatStarts = true;
        removeHeroAnimated();
      }
    }, true);

    // 3. Enter в поле ввода (capture — раньше Svelte-обработчика)
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.shiftKey) return;
      const target = event.target;
      if (!(target instanceof Element)) return;

      const inChatInput =
        target.closest('#chat-pane textarea') ||
        target.closest('#chat-pane [contenteditable="true"]') ||
        target.closest('#chat-pane input[type="text"]');

      if (inChatInput) {
        injectDRPrefix(); // перед тем как Svelte обработает keydown
        suppressHeroUntilChatStarts = true;
        removeHeroImmediately();
      }
    }, true);
  }

  // ─── Floating gradient orbs (background decoration) ─────────────────────────
  function mountOrbBackground() {
    const ORB_ID = "gpthub-orb-bg";
    if (document.getElementById(ORB_ID)) return;

    const container = document.createElement("div");
    container.id = ORB_ID;
    container.style.cssText = [
      "position:fixed",
      "inset:0",
      "pointer-events:none",
      "z-index:0",
      "overflow:hidden",
    ].join(";");

    const orbs = [
      { color: "rgba(99,102,241,0.18)",  size: 600, x: "15%",  y: "20%" },
      { color: "rgba(168,85,247,0.14)",  size: 500, x: "75%",  y: "60%" },
      { color: "rgba(34,211,238,0.12)",  size: 450, x: "55%",  y: "10%" },
      { color: "rgba(244,114,182,0.10)", size: 400, x: "30%",  y: "75%" },
    ];

    orbs.forEach((orb, i) => {
      const el = document.createElement("div");
      el.style.cssText = [
        "position:absolute",
        `width:${orb.size}px`,
        `height:${orb.size}px`,
        `left:${orb.x}`,
        `top:${orb.y}`,
        "transform:translate(-50%,-50%)",
        `background:radial-gradient(circle,${orb.color} 0%,transparent 70%)`,
        "filter:blur(40px)",
        "border-radius:50%",
      ].join(";");
      container.appendChild(el);

      if (_anime) {
        const dx = (i % 2 === 0 ? 1 : -1) * (30 + i * 12);
        const dy = (i % 2 === 0 ? -1 : 1) * (25 + i * 10);
        _anime.animate(el, {
          translateX: [0, dx],
          translateY: [0, dy],
          duration: 7000 + i * 1500,
          loop: true,
          alternate: true,
          ease: "inOut(2)",
        });
      }
    });

    document.body.insertBefore(container, document.body.firstChild);
  }

  // ─── Boot ────────────────────────────────────────────────────────────────────
  function boot() {
    installDRFetchPatch();
    attachImmediateHideHooks();
    mountOrbBackground();
    mountHero();
    mountDRToggle();
    hideNativeInputPrompt();
    hideDefaultSuggestions();
    hideOpenWebUIVersionFooter();
  }

  let scheduled = false;
  function scheduleBoot() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      boot();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }

  window.addEventListener("load", boot);

  new MutationObserver(() => {
    scheduleBoot();
  }).observe(document.documentElement, {
    childList: true,
    subtree: true
  });
})();
