# SiteStock — Basic Inventory Management

A lightweight, offline-ready inventory tracking web application designed for managing site stock items, quantities, categories, low-stock alerts, and quick `- / +` stock adjustments.

## Features
- **Live KPI Overview:** Track total items, low-stock alerts, out-of-stock items, and total inventory value with currency switching.
- **Fast Stock Adjustments:** Inline `−` / `+` buttons for quick stock-in and stock-out updates.
- **Search & Filtering:** Filter items by name/SKU, category, or stock status.
- **CSV Export:** Download your current inventory snapshot for reporting or backup.
- **Offline-First Ready:** Includes an IndexedDB outbox queue and idempotent replay structure for low-connectivity environments (and `localStorage` fallback for standalone demo mode).

## Repository Structure

```text
site-stock-inventory/
├── web/
│   ├── inventory_manager.html   # Main frontend web app
│   ├── inventory-api.js         # API client adapter (Bearer token + idempotency)
│   └── offline-store.js         # IndexedDB cache and offline sync queue
├── .gitignore                   # Excludes local env/secrets and temp files
└── README.md                    # Project documentation
