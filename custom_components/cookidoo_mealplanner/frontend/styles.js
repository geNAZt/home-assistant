/**
 * Shadow DOM stylesheet for Cookidoo Mealplanner Card.
 */

export const CARD_STYLES = `
      :host {
        display: block;
        --mp-green: #067a46;
        --mp-green-hover: #056539;
        --mp-green-soft: rgba(6, 122, 70, 0.12);
        --mp-lime: #91c11e;
        --mp-amber: #d97706;
        --mp-amber-soft: rgba(217, 119, 6, 0.14);
        --mp-red: #dc2626;
        --mp-red-soft: rgba(220, 38, 38, 0.13);
        --mp-indigo: #4f46e5;
        --mp-indigo-soft: rgba(79, 70, 229, 0.12);
        --mp-ice: #0284c7;
        --mp-ice-soft: rgba(2, 132, 199, 0.12);
        --mp-radius: 16px;
        --mp-card-bg: var(--ha-card-background, var(--card-background-color, #ffffff));
        --mp-bg-subtle: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
        --mp-text: var(--primary-text-color, #1f2937);
        --mp-muted: var(--secondary-text-color, #6b7280);
        --mp-border: var(--divider-color, rgba(127, 127, 127, 0.2));
      }

      * { box-sizing: border-box; }

      ha-card {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: var(--ha-card-border-radius, 18px);
        overflow: hidden;
        position: relative;
        font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
      }

      .shell {
        padding: 16px 18px 20px;
      }

      /* Top Tabs */
      .tabs-bar {
        display: grid;
        grid-template-columns: repeat(5, 1fr);
        gap: 6px;
        background: var(--mp-bg-subtle);
        padding: 5px;
        border-radius: 14px;
        margin-bottom: 16px;
      }

      /* Multi-Week Switcher */
      .week-nav-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 8px 10px;
        margin-bottom: 14px;
      }

      .week-pills {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: center;
        gap: 6px;
        flex: 1;
      }

      .week-pill {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: 999px;
        padding: 6px 11px;
        font-size: 12px;
        font-weight: 600;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        gap: 5px;
        transition: all 0.15s ease;
      }

      .week-pill:hover:not(:disabled) {
        border-color: var(--mp-green);
      }

      .week-pill.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
        box-shadow: 0 2px 6px rgba(6, 122, 70, 0.25);
      }

      .tab-btn {
        appearance: none;
        border: none;
        background: transparent;
        color: var(--mp-muted);
        font-size: 14px;
        font-weight: 600;
        padding: 10px 8px;
        border-radius: 10px;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        transition: all 0.18s ease;
        min-height: 42px;
      }

      .tab-btn.active {
        background: var(--mp-card-bg);
        color: var(--mp-green);
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.08);
      }

      .tab-badge {
        background: var(--mp-green);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
      }

      /* Header Bar */
      .week-header {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        margin-bottom: 14px;
      }

      .week-title-group h2 {
        margin: 0;
        font-size: 20px;
        font-weight: 700;
        letter-spacing: -0.01em;
      }

      .week-meta {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
        margin-top: 5px;
      }

      .status-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 12px;
        font-weight: 700;
        padding: 4px 10px;
        border-radius: 999px;
      }

      .status-pill.draft {
        background: var(--mp-amber-soft);
        color: var(--mp-amber);
      }

      .status-pill.committed {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .status-pill.rank-loading {
        background: rgba(124, 58, 237, 0.14);
        color: #6d28d9;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }

      .spinner {
        display: inline-block;
        width: 14px;
        height: 14px;
        border-radius: 50%;
        border: 2px solid currentColor;
        border-right-color: transparent;
        animation: cookidoo-spin 0.8s linear infinite;
        flex: 0 0 auto;
      }

      .spinner-sm {
        width: 12px;
        height: 12px;
        border-width: 2px;
        vertical-align: -2px;
        margin-right: 6px;
      }

      @keyframes cookidoo-spin {
        to { transform: rotate(360deg); }
      }

      .status-pill.generating {
        background: rgba(59, 130, 246, 0.14);
        color: #2563eb;
        display: inline-flex;
        align-items: center;
        gap: 6px;
      }

      .pool-meta {
        font-size: 12px;
        color: var(--mp-muted);
      }

      .header-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
      }

      .btn {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-card-bg);
        color: var(--mp-text);
        font-size: 13px;
        font-weight: 600;
        padding: 9px 14px;
        border-radius: 11px;
        cursor: pointer;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 6px;
        min-height: 38px;
        transition: transform 0.12s ease, background 0.15s ease, border-color 0.15s ease;
      }

      .btn:hover:not(:disabled) {
        background: var(--mp-bg-subtle);
      }

      .btn:active:not(:disabled) {
        transform: scale(0.98);
      }

      .btn:disabled {
        opacity: 0.55;
        cursor: not-allowed;
      }

      .btn-primary {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #ffffff;
      }

      .btn-primary:hover:not(:disabled) {
        background: var(--mp-green-hover);
      }

      .btn-sm {
        padding: 6px 10px;
        font-size: 12px;
        min-height: 34px;
        border-radius: 9px;
      }

      .btn-icon {
        padding: 6px 9px;
        min-width: 36px;
      }

      .btn-icon.loved {
        color: #e11d48;
        border-color: rgba(225, 29, 72, 0.35);
        background: rgba(225, 29, 72, 0.08);
      }

      .btn-icon.locked {
        color: var(--mp-green);
        border-color: rgba(6, 122, 70, 0.45);
        background: var(--mp-green-soft);
      }

      /* Weekday quick toggles */
      .day-strip {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        margin-bottom: 16px;
      }

      .day-chip {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: transparent;
        color: var(--mp-muted);
        border-radius: 999px;
        padding: 5px 12px;
        font-size: 12px;
        font-weight: 700;
        cursor: pointer;
        transition: all 0.15s ease;
      }

      .day-chip.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
      }

      /* HelloFresh Recipe Card Grid */
      .cards-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(295px, 1fr));
        gap: 16px;
      }

      .recipe-card {
        border: 1px solid var(--mp-border);
        border-radius: var(--mp-radius);
        overflow: hidden;
        background: var(--mp-card-bg);
        display: flex;
        flex-direction: column;
        transition: box-shadow 0.2s ease, transform 0.18s ease, border-color 0.2s ease;
      }

      .recipe-card.is-locked {
        border-color: rgba(6, 122, 70, 0.5);
        box-shadow: 0 0 0 1px rgba(6, 122, 70, 0.25);
      }

      .photo-wrap {
        position: relative;
        width: 100%;
        aspect-ratio: 16 / 9;
        background: linear-gradient(135deg, #1f4037, #99f2c8);
        overflow: hidden;
        cursor: pointer;
      }

      .photo-wrap img {
        width: 100%;
        height: 100%;
        object-fit: cover;
        display: block;
        transition: transform 0.35s ease;
      }

      .recipe-card:hover .photo-wrap img {
        transform: scale(1.03);
      }

      .photo-placeholder {
        width: 100%;
        height: 100%;
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 42px;
        background: linear-gradient(135deg, rgba(6, 122, 70, 0.22), rgba(145, 193, 30, 0.22));
      }

      .photo-gradient {
        position: absolute;
        inset: 0;
        background: linear-gradient(
          180deg,
          rgba(0, 0, 0, 0.45) 0%,
          rgba(0, 0, 0, 0.0) 45%,
          rgba(0, 0, 0, 0.62) 100%
        );
        pointer-events: none;
      }

      .photo-top {
        position: absolute;
        top: 10px;
        left: 10px;
        right: 10px;
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: 6px;
      }

      .photo-pills-right {
        display: flex;
        flex-wrap: wrap;
        justify-content: flex-end;
        gap: 5px;
      }

      .weekday-badge {
        background: rgba(17, 24, 39, 0.8);
        backdrop-filter: blur(6px);
        color: #fff;
        font-size: 12px;
        font-weight: 700;
        padding: 5px 10px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .rating-pill {
        background: rgba(254, 243, 199, 0.96);
        color: #92400e;
        font-size: 11px;
        font-weight: 800;
        padding: 4px 8px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .time-pill {
        background: rgba(255, 255, 255, 0.93);
        color: #111827;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
        white-space: nowrap;
      }

      .photo-bottom-left {
        position: absolute;
        bottom: 10px;
        left: 10px;
        background: rgba(17, 24, 39, 0.78);
        backdrop-filter: blur(4px);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
      }

      .photo-bottom-left.is-fav {
        background: rgba(190, 18, 60, 0.88);
      }

      .photo-bottom-lock {
        position: absolute;
        bottom: 10px;
        right: 10px;
        background: var(--mp-green);
        color: #fff;
        font-size: 11px;
        font-weight: 700;
        padding: 4px 9px;
        border-radius: 999px;
      }

      .card-body {
        padding: 13px 14px 14px;
        display: flex;
        flex-direction: column;
        gap: 10px;
        flex: 1;
      }

      .recipe-title {
        margin: 0;
        font-size: 16px;
        font-weight: 700;
        line-height: 1.3;
        cursor: pointer;
      }

      .recipe-title:hover {
        color: var(--mp-green);
      }

      .badges-col {
        display: flex;
        flex-direction: column;
        gap: 5px;
      }

      .synergy-badge {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font-size: 12px;
        font-weight: 600;
        color: var(--mp-green);
        background: var(--mp-green-soft);
        padding: 5px 9px;
        border-radius: 8px;
        line-height: 1.3;
      }

      .vp-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        font-weight: 700;
        color: var(--mp-ice);
        background: var(--mp-ice-soft);
        padding: 4px 8px;
        border-radius: 8px;
        line-height: 1.3;
      }

      .vp-leftover-badge {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 11px;
        font-weight: 600;
        color: var(--mp-green);
        background: var(--mp-green-soft);
        padding: 2px 7px;
        border-radius: 999px;
      }

      .sub-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        font-weight: 600;
        color: var(--mp-amber);
        background: var(--mp-amber-soft);
        padding: 4px 8px;
        border-radius: 8px;
      }

      .unavail-pill {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        font-size: 11.5px;
        font-weight: 600;
        color: var(--mp-red);
        background: var(--mp-red-soft);
        padding: 4px 8px;
        border-radius: 8px;
        line-height: 1.3;
      }

      .fp-catalog-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 10px 14px;
        margin-bottom: 14px;
      }

      .vp-card {
        border: 1px solid rgba(2, 132, 199, 0.35);
        background: var(--mp-ice-soft);
        border-radius: 14px;
        padding: 12px 14px;
        margin-bottom: 16px;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }

      .vp-card-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        flex-wrap: wrap;
      }

      .vp-card-title {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }

      .vp-card-collapsed {
        padding: 8px 14px;
      }

      .vp-form-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
      }

      .vp-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        background: var(--mp-card-bg);
        border: 1px solid var(--mp-border);
        border-radius: 11px;
        padding: 8px 11px;
      }

      .fp-catalog-info {
        display: flex;
        flex-direction: column;
        gap: 2px;
        font-size: 12.5px;
      }

      .sku-thumb {
        width: 36px;
        height: 36px;
        border-radius: 8px;
        object-fit: cover;
        flex-shrink: 0;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
      }

      .sku-plan-line {
        font-size: 12px;
        font-weight: 500;
        color: var(--mp-text);
      }

      .sku-active-box {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 12px;
        padding: 10px 12px;
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .sku-custom-box {
        border-top: 1px dashed var(--mp-border);
        padding-top: 8px;
        margin-top: 2px;
        display: flex;
        flex-direction: column;
        gap: 6px;
      }

      .sku-picker-list {
        max-height: 280px;
        overflow-y: auto;
        display: flex;
        flex-direction: column;
        gap: 6px;
        margin-top: 4px;
      }

      .sku-option {
        appearance: none;
        width: 100%;
        text-align: left;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 11px;
        padding: 8px 10px;
        display: flex;
        align-items: center;
        gap: 10px;
        cursor: pointer;
        transition: border-color 0.14s ease, background 0.14s ease;
      }

      .sku-option:hover:not(:disabled) {
        border-color: var(--mp-green);
        background: var(--mp-card-bg);
      }

      .sku-option.selected {
        border-color: var(--mp-green);
        background: var(--mp-green-soft);
      }

      .sku-option.unavail {
        opacity: 0.65;
      }

      .sku-option-main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .sku-option-title {
        font-size: 13px;
        font-weight: 600;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
      }

      .sku-option-meta {
        font-size: 11px;
        color: var(--mp-muted);
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
      }

      .sku-option-right {
        display: flex;
        flex-direction: column;
        align-items: flex-end;
        gap: 2px;
        flex-shrink: 0;
      }

      .sku-price {
        font-size: 13px;
        font-weight: 700;
        color: var(--mp-text);
      }

      .sku-avail-badge {
        font-size: 11px;
        font-weight: 700;
        padding: 2px 7px;
        border-radius: 999px;
      }

      .sku-avail-badge.ok {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .sku-avail-badge.no {
        background: var(--mp-red-soft);
        color: var(--mp-red);
      }

      /* 5-Suggestions Picker inside each Day Card */
      .suggestions-wrap {
        margin-top: 2px;
        padding-top: 8px;
        border-top: 1px dashed var(--mp-border);
        display: flex;
        flex-direction: column;
        gap: 6px;
      }

      .suggestions-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        font-size: 11.5px;
        font-weight: 700;
        color: var(--mp-muted);
      }

      .suggestions-list {
        display: flex;
        flex-direction: column;
        gap: 5px;
      }

      .suggestion-item {
        appearance: none;
        width: 100%;
        text-align: left;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 10px;
        padding: 5px 8px;
        display: flex;
        align-items: center;
        gap: 8px;
        cursor: pointer;
        transition: all 0.14s ease;
      }

      .suggestion-item:hover:not(:disabled) {
        border-color: var(--mp-green);
        background: var(--mp-card-bg);
      }

      .suggestion-item.active {
        border-color: var(--mp-green);
        background: var(--mp-green-soft);
      }

      .suggestion-thumb {
        width: 34px;
        height: 34px;
        border-radius: 7px;
        object-fit: cover;
        flex-shrink: 0;
        background: var(--mp-card-bg);
        display: flex;
        align-items: center;
        justify-content: center;
        font-size: 16px;
      }

      .suggestion-info {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 1px;
      }

      .suggestion-title {
        font-size: 12px;
        font-weight: 600;
        line-height: 1.25;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }

      .suggestion-meta {
        font-size: 10.5px;
        color: var(--mp-muted);
      }

      .suggestion-check {
        font-size: 12px;
        font-weight: 800;
        color: var(--mp-green);
        flex-shrink: 0;
      }

      .card-controls {
        margin-top: auto;
        padding-top: 8px;
        border-top: 1px solid var(--mp-border);
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .controls-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        flex-wrap: wrap;
      }

      .controls-left {
        display: flex;
        gap: 6px;
        flex-wrap: wrap;
      }

      .controls-right {
        display: flex;
        gap: 5px;
      }

      .stepper {
        display: inline-flex;
        align-items: center;
        border: 1px solid var(--mp-border);
        border-radius: 9px;
        overflow: hidden;
        background: var(--mp-bg-subtle);
      }

      .stepper button {
        appearance: none;
        border: none;
        background: transparent;
        color: var(--mp-text);
        font-weight: 700;
        font-size: 15px;
        width: 30px;
        height: 30px;
        cursor: pointer;
      }

      .stepper span {
        font-size: 12px;
        font-weight: 700;
        padding: 0 6px;
        white-space: nowrap;
      }

      /* Sticky Bottom Bar */
      .sticky-bar {
        position: sticky;
        bottom: 8px;
        margin-top: 18px;
        background: var(--mp-card-bg);
        border: 1px solid var(--mp-border);
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.14);
        border-radius: 16px;
        padding: 12px 16px;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        z-index: 5;
      }

      .sticky-summary {
        font-size: 14px;
        font-weight: 600;
      }

      .sticky-cta {
        font-size: 15px;
        padding: 11px 18px;
        border-radius: 12px;
        font-weight: 700;
      }

      /* Tab 2: Einkauf & Vorrat */
      .shop-section {
        margin-bottom: 18px;
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        overflow: hidden;
      }

      .shop-section-header {
        padding: 12px 14px;
        background: var(--mp-bg-subtle);
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        font-weight: 700;
        font-size: 14px;
      }

      .shop-list {
        display: flex;
        flex-direction: column;
      }

      .shop-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding: 10px 14px;
        border-top: 1px solid var(--mp-border);
      }

      .shop-row-actions {
        display: flex;
        align-items: center;
        gap: 6px;
        flex-shrink: 0;
      }

      .shop-row-left {
        display: flex;
        align-items: center;
        gap: 12px;
        flex: 1;
        min-width: 0;
        cursor: pointer;
      }

      .shop-check {
        width: 22px;
        height: 22px;
        accent-color: var(--mp-green);
        cursor: pointer;
        flex-shrink: 0;
      }

      .shop-main {
        display: flex;
        flex-direction: column;
        gap: 3px;
        min-width: 0;
      }

      .shop-title {
        font-size: 14px;
        font-weight: 600;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
      }

      .shop-title.unchecked {
        text-decoration: line-through;
        color: var(--mp-muted);
      }

      .shop-sub {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        font-size: 11.5px;
        color: var(--mp-muted);
      }

      .fp-chip {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        padding: 2px 7px;
        border-radius: 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 11px;
      }

      .stock-dot {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 11.5px;
        font-weight: 600;
        padding: 2px 7px;
        border-radius: 999px;
      }

      .stock-dot.in_stock {
        background: var(--mp-green-soft);
        color: var(--mp-green);
      }

      .stock-dot.not_found {
        background: var(--mp-red-soft);
        color: var(--mp-red);
      }

      .stock-dot.unchecked {
        background: var(--mp-amber-soft);
        color: var(--mp-amber);
      }

      .accordion-btn {
        appearance: none;
        border: none;
        width: 100%;
        text-align: left;
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        padding: 12px 14px;
        font-size: 13.5px;
        font-weight: 600;
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: space-between;
      }

      .commit-box {
        border: 1px solid rgba(6, 122, 70, 0.35);
        background: var(--mp-green-soft);
        border-radius: 16px;
        padding: 16px;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .commit-toggle {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13.5px;
        font-weight: 600;
        cursor: pointer;
      }

      .commit-cta {
        width: 100%;
        padding: 14px 18px;
        font-size: 16px;
        font-weight: 700;
        border-radius: 12px;
      }

      .progress-card {
        background: var(--mp-card-bg);
        border: 1px solid var(--mp-border);
        border-radius: 12px;
        padding: 12px 14px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        font-size: 13.5px;
        font-weight: 600;
      }

      .progress-step.done { color: var(--mp-green); }
      .progress-step.running { color: var(--mp-amber); }
      .progress-step.pending { color: var(--mp-muted); }

      /* Tab 3: Geschmacksprofil */
      .profile-grid {
        display: flex;
        flex-direction: column;
        gap: 16px;
      }

      .profile-card {
        border: 1px solid var(--mp-border);
        border-radius: 14px;
        padding: 14px 16px;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .profile-card h3 {
        margin: 0;
        font-size: 15px;
        font-weight: 700;
      }

      .field-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }

      .field-label {
        font-size: 13px;
        font-weight: 600;
      }

      .chips-wrap {
        display: flex;
        flex-wrap: wrap;
        gap: 7px;
      }

      .chip {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 6px 11px;
        border-radius: 999px;
        font-size: 12.5px;
        font-weight: 600;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
      }

      .chip.good {
        background: var(--mp-green-soft);
        border-color: rgba(6, 122, 70, 0.3);
        color: var(--mp-green);
      }

      .chip.bad {
        background: var(--mp-red-soft);
        border-color: rgba(220, 38, 38, 0.25);
        color: var(--mp-red);
      }

      .chip button {
        appearance: none;
        border: none;
        background: transparent;
        color: inherit;
        font-weight: 700;
        cursor: pointer;
        padding: 0 2px;
        font-size: 13px;
      }

      .inline-add {
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }

      input[type="text"],
      input[type="number"],
      select,
      textarea {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border: 1px solid var(--mp-border);
        border-radius: 10px;
        padding: 8px 11px;
        font-size: 13.5px;
        font-family: inherit;
      }

      input[type="text"]:focus,
      input[type="number"]:focus,
      textarea:focus {
        outline: 2px solid var(--mp-green);
        border-color: transparent;
      }

      textarea {
        width: 100%;
        min-height: 68px;
        resize: vertical;
      }

      input[type="range"] {
        accent-color: var(--mp-green);
        width: 190px;
      }

      .sub-table {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .sub-row {
        display: grid;
        grid-template-columns: 1fr auto 1fr auto;
        align-items: center;
        gap: 8px;
        font-size: 13px;
        background: var(--mp-bg-subtle);
        padding: 7px 10px;
        border-radius: 10px;
      }

      .sub-rule-badge {
        display: inline-block;
        font-size: 11px;
        font-weight: 700;
        color: var(--mp-amber);
        background: var(--mp-amber-soft);
        padding: 2px 6px;
        border-radius: 6px;
        margin-left: 6px;
      }

      .sub-form-grid {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
      }

      .banned-list {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .banned-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding: 7px 10px;
        border-radius: 10px;
        background: var(--mp-bg-subtle);
      }

      .banned-item-left {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13px;
        font-weight: 600;
      }

      .banned-item img {
        width: 44px;
        height: 30px;
        border-radius: 6px;
        object-fit: cover;
      }

      /* Empty state */
      .empty-state {
        text-align: center;
        padding: 36px 20px;
        border: 2px dashed var(--mp-border);
        border-radius: 16px;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 12px;
      }

      .empty-state .big-emoji {
        font-size: 46px;
      }

      /* Modal */
      .modal-backdrop {
        position: fixed;
        inset: 0;
        background: rgba(0, 0, 0, 0.56);
        backdrop-filter: blur(3px);
        z-index: 999;
        display: flex;
        align-items: center;
        justify-content: center;
        padding: 16px;
      }

      .modal {
        background: var(--mp-card-bg);
        color: var(--mp-text);
        border-radius: 18px;
        width: 100%;
        max-width: 780px;
        max-height: 88vh;
        display: flex;
        flex-direction: column;
        overflow: hidden;
        box-shadow: 0 20px 50px rgba(0, 0, 0, 0.35);
      }

      .modal-header {
        padding: 14px 18px;
        border-bottom: 1px solid var(--mp-border);
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
      }

      .modal-header h3 {
        margin: 0;
        font-size: 17px;
        font-weight: 700;
      }

      .modal-body {
        padding: 16px 18px;
        overflow-y: auto;
        display: flex;
        flex-direction: column;
        gap: 12px;
      }

      .filter-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .filter-chip {
        appearance: none;
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        color: var(--mp-text);
        border-radius: 999px;
        padding: 6px 12px;
        font-size: 12.5px;
        font-weight: 600;
        cursor: pointer;
        transition: all 0.15s ease;
      }

      .filter-chip.active {
        background: var(--mp-green);
        border-color: var(--mp-green);
        color: #fff;
      }

      .picker-results {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
        gap: 12px;
      }

      .picker-card {
        border: 1px solid var(--mp-border);
        border-radius: 13px;
        overflow: hidden;
        background: var(--mp-card-bg);
        display: flex;
        flex-direction: column;
        transition: border-color 0.15s ease, transform 0.12s ease;
      }

      .picker-card:hover {
        border-color: var(--mp-green);
        transform: translateY(-1px);
      }

      .picker-card-photo {
        position: relative;
        height: 120px;
        background: var(--mp-bg-subtle);
      }

      .picker-card-photo img {
        width: 100%;
        height: 100%;
        object-fit: cover;
        display: block;
      }

      .picker-card-badge {
        position: absolute;
        top: 7px;
        right: 7px;
        background: rgba(254, 243, 199, 0.96);
        color: #92400e;
        font-size: 11px;
        font-weight: 800;
        padding: 3px 7px;
        border-radius: 999px;
      }

      .picker-card-fav {
        position: absolute;
        top: 7px;
        left: 7px;
        background: rgba(190, 18, 60, 0.9);
        color: #fff;
        font-size: 10.5px;
        font-weight: 700;
        padding: 3px 7px;
        border-radius: 999px;
      }

      .picker-card-body {
        padding: 10px;
        display: flex;
        flex-direction: column;
        gap: 6px;
        flex: 1;
      }

      .picker-card-title {
        font-size: 13.5px;
        font-weight: 700;
        line-height: 1.25;
      }

      .picker-card-meta {
        font-size: 11.5px;
        color: var(--mp-muted);
      }

      .picker-card-cta {
        margin-top: auto;
        width: 100%;
      }

      .pagination-bar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 10px;
        padding-top: 8px;
        border-top: 1px solid var(--mp-border);
        font-size: 12.5px;
        color: var(--mp-muted);
      }

      .nutrition-pills {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
      }

      .nutrition-pill {
        font-size: 11.5px;
        font-weight: 600;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 8px;
        padding: 4px 8px;
      }

      /* Toast */
      .toast {
        position: fixed;
        bottom: 20px;
        left: 50%;
        transform: translateX(-50%);
        background: #111827;
        color: #ffffff;
        padding: 10px 18px;
        border-radius: 999px;
        font-size: 13.5px;
        font-weight: 600;
        box-shadow: 0 8px 24px rgba(0, 0, 0, 0.25);
        z-index: 1200;
      }

      .toast.error {
        background: var(--mp-red);
      }

      /* Favorite Trainer Tab */
      .trainer-insight-box {
        border: 1px solid rgba(79, 70, 229, 0.3);
        background: var(--mp-indigo-soft);
        border-radius: 14px;
        padding: 12px 14px;
        margin-bottom: 14px;
        display: flex;
        flex-direction: column;
        gap: 8px;
        font-size: 13px;
      }

      .trainer-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(225px, 1fr));
        gap: 12px;
        margin-top: 12px;
      }

      .trainer-actions {
        display: flex;
        gap: 6px;
        margin-top: auto;
      }

      .trainer-actions .btn {
        flex: 1;
      }

      .btn.active-love {
        background: rgba(225, 29, 72, 0.14);
        border-color: rgba(225, 29, 72, 0.5);
        color: #be123c;
      }

      .btn.active-ban {
        background: var(--mp-red-soft);
        border-color: rgba(220, 38, 38, 0.5);
        color: var(--mp-red);
      }

      .crawl-progress-track {
        width: 100%;
        height: 10px;
        border-radius: 999px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        overflow: hidden;
      }

      .crawl-progress-fill {
        height: 100%;
        background: linear-gradient(90deg, var(--mp-green), var(--mp-lime));
        border-radius: 999px;
        transition: width 0.3s ease;
      }

      .crawl-stats-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: 8px;
      }

      .crawl-stat-box {
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        border-radius: 10px;
        padding: 8px 10px;
        display: flex;
        flex-direction: column;
        gap: 2px;
      }

      .crawl-stat-val {
        font-size: 14px;
        font-weight: 700;
      }

      .crawl-stat-lbl {
        font-size: 11px;
        color: var(--mp-muted);
      }

      .toggle-check-row {
        display: flex;
        align-items: center;
        gap: 10px;
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
      }

      .toggle-check-row input[type="checkbox"] {
        width: 18px;
        height: 18px;
        accent-color: var(--mp-green);
        cursor: pointer;
      }

      /* ---------- Audit tab ---------- */
      .audit-translation {
        border: 1px solid var(--mp-border);
        background: var(--mp-bg-subtle);
        border-radius: 12px;
        padding: 10px 12px;
        margin-bottom: 12px;
      }
      .audit-translation-title {
        font-weight: 700;
        font-size: 13.5px;
        display: flex;
        align-items: center;
        gap: 8px;
        margin-bottom: 4px;
      }
      .audit-translation-meta {
        display: flex;
        flex-direction: column;
        gap: 2px;
        font-size: 12.5px;
        color: var(--mp-muted);
      }
      .audit-stats {
        display: grid;
        grid-template-columns: repeat(3, 1fr);
        gap: 8px;
        margin-bottom: 12px;
      }
      .audit-stat {
        border: 1px solid var(--mp-border);
        border-radius: 12px;
        padding: 8px 10px;
        display: flex;
        flex-direction: column;
        align-items: flex-start;
      }
      .audit-stat.bad { background: var(--mp-red-soft); border-color: rgba(220, 38, 38, 0.25); }
      .audit-stat-value { font-size: 18px; font-weight: 800; }
      .audit-stat.bad .audit-stat-value { color: var(--mp-red); }
      .audit-stat-label { font-size: 12px; color: var(--mp-muted); }
      .audit-list {
        display: flex;
        flex-direction: column;
        gap: 6px;
        margin-top: 10px;
      }
      .audit-entry {
        border: 1px solid var(--mp-border);
        border-left: 4px solid var(--mp-green);
        border-radius: 10px;
        background: var(--mp-card-bg);
        overflow: hidden;
      }
      .audit-entry.is-error { border-left-color: var(--mp-red); }
      .audit-entry-head {
        appearance: none;
        width: 100%;
        border: none;
        background: transparent;
        color: var(--mp-text);
        font: inherit;
        cursor: pointer;
        display: grid;
        grid-template-columns: auto 1fr auto auto auto;
        align-items: center;
        gap: 10px;
        padding: 8px 10px;
        text-align: left;
        font-size: 13px;
      }
      .audit-entry-head:hover { background: var(--mp-bg-subtle); }
      .audit-time { color: var(--mp-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
      .audit-purpose { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .audit-duration { color: var(--mp-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
      .audit-chevron { color: var(--mp-muted); }
      .audit-badge {
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 11.5px;
        font-weight: 700;
        white-space: nowrap;
      }
      .audit-badge.ok { background: var(--mp-green-soft); color: var(--mp-green); }
      .audit-badge.err { background: var(--mp-red-soft); color: var(--mp-red); }
      .audit-entry-body {
        border-top: 1px solid var(--mp-border);
        padding: 8px 10px 10px;
        font-size: 12.5px;
      }
      .audit-kv { margin-bottom: 6px; word-break: break-all; }
      .audit-error-text { color: var(--mp-red); }
      .audit-block-label {
        font-size: 11.5px;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--mp-muted);
        margin: 8px 0 3px;
      }
      .audit-pre {
        margin: 0;
        padding: 8px;
        border-radius: 8px;
        background: var(--mp-bg-subtle);
        border: 1px solid var(--mp-border);
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 11.5px;
        line-height: 1.45;
        white-space: pre-wrap;
        word-break: break-word;
        max-height: 320px;
        overflow: auto;
        user-select: text;
      }

      @media (max-width: 600px) {
        .shell { padding: 12px; }
        .tabs-bar { grid-template-columns: repeat(3, 1fr); }
        .audit-entry-head { grid-template-columns: 1fr auto auto; }
        .audit-entry-head .audit-time { grid-column: 1 / -1; font-size: 11.5px; }
        .audit-entry-head .audit-chevron { display: none; }
        .tab-btn { font-size: 12.5px; padding: 8px 4px; }
        .cards-grid { grid-template-columns: 1fr; }
        .sub-row { grid-template-columns: 1fr; }
      }
`;
