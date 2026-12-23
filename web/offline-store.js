const DB_NAME = "sitestock_offline_v1";
const DB_VERSION = 1;

function openOfflineDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);

    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("items_cache")) {
        db.createObjectStore("items_cache", { keyPath: "id" });
      }
      if (!db.objectStoreNames.contains("outbox_queue")) {
        const outbox = db.createObjectStore("outbox_queue", {
          keyPath: "seq",
          autoIncrement: true,
        });
        outbox.createIndex("by_status", "status", { unique: false });
      }
    };

    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

function txDone(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

export const OfflineStore = {
  async readItems() {
    const db = await openOfflineDb();
    const tx = db.transaction("items_cache", "readonly");
    const store = tx.objectStore("items_cache");
    return new Promise((resolve, reject) => {
      const req = store.getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  },

  async writeItems(items) {
    const db = await openOfflineDb();
    const tx = db.transaction("items_cache", "readwrite");
    const store = tx.objectStore("items_cache");
    store.clear();
    for (const item of items) {
      store.put(item);
    }
    await txDone(tx);
  },

  async enqueue(op) {
    const db = await openOfflineDb();
    const tx = db.transaction("outbox_queue", "readwrite");
    tx.objectStore("outbox_queue").add({
      idempotency_key: op.idempotency_key || crypto.randomUUID(),
      type: op.type, // "CREATE" | "UPDATE" | "ADJUST" | "DELETE"
      item_id: op.item_id ?? null,
      payload: op.payload ?? null,
      status: "pending", // "pending" | "conflict"
      attempts: 0,
      last_error: null,
      created_at: new Date().toISOString(),
    });
    await txDone(tx);
  },

  async listOutbox() {
    const db = await openOfflineDb();
    const tx = db.transaction("outbox_queue", "readonly");
    return new Promise((resolve, reject) => {
      const req = tx.objectStore("outbox_queue").getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  },

  async removeOutbox(seq) {
    const db = await openOfflineDb();
    const tx = db.transaction("outbox_queue", "readwrite");
    tx.objectStore("outbox_queue").delete(seq);
    await txDone(tx);
  },

  async incrementAttempt(seq) {
    const db = await openOfflineDb();
    const tx = db.transaction("outbox_queue", "readwrite");
    const store = tx.objectStore("outbox_queue");
    const req = store.get(seq);
    req.onsuccess = () => {
      const row = req.result;
      if (!row) return;
      row.attempts = (row.attempts || 0) + 1;
      store.put(row);
    };
    await txDone(tx);
  },

  async markConflict(seq, message) {
    const db = await openOfflineDb();
    const tx = db.transaction("outbox_queue", "readwrite");
    const store = tx.objectStore("outbox_queue");
    const req = store.get(seq);
    req.onsuccess = () => {
      const row = req.result;
      if (!row) return;
      row.status = "conflict";
      row.last_error = message;
      store.put(row);
    };
    await txDone(tx);
  },
};
