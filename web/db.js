// IndexedDB storage for offline drawing metadata, PDF blobs, and queued status updates
const DB_NAME = "SpoolDrawingsOfflineDB";
const DB_VERSION = 1;

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = (event) => {
      const db = event.target.result;
      if (!db.objectStoreNames.contains("drawings")) {
        db.createObjectStore("drawings", { keyPath: "id" });
      }
      if (!db.objectStoreNames.contains("pdfs")) {
        db.createObjectStore("pdfs", { keyPath: "id" });
      }
      if (!db.objectStoreNames.contains("pending_updates")) {
        db.createObjectStore("pending_updates", { keyPath: "id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function idbGetAll(storeName) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readonly");
    const req = tx.objectStore(storeName).getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => reject(req.error);
  });
}

async function idbGet(storeName, key) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readonly");
    const req = tx.objectStore(storeName).get(key);
    req.onsuccess = () => resolve(req.result || null);
    req.onerror = () => reject(req.error);
  });
}

async function idbPut(storeName, value) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readwrite");
    tx.objectStore(storeName).put(value);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function idbReplaceDrawings(drawings) {
  const db = await openDb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction("drawings", "readwrite");
    tx.objectStore("drawings").clear();
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });

  const CHUNK_SIZE = 5000;
  for (let i = 0; i < drawings.length; i += CHUNK_SIZE) {
    const slice = drawings.slice(i, i + CHUNK_SIZE);
    await new Promise((resolve, reject) => {
      const tx = db.transaction("drawings", "readwrite");
      const store = tx.objectStore("drawings");
      for (const item of slice) {
        store.put(item);
      }
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }
}

async function idbDelete(storeName, key) {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, "readwrite");
    tx.objectStore(storeName).delete(key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

window.SpoolDB = {
  getAllDrawings: () => idbGetAll("drawings"),
  replaceDrawings: idbReplaceDrawings,
  saveDrawing: (item) => idbPut("drawings", item),
  getPdfRecord: (id) => idbGet("pdfs", id),
  getAllPdfRecords: () => idbGetAll("pdfs"),
  savePdfRecord: (record) => idbPut("pdfs", record),
  getPendingUpdates: () => idbGetAll("pending_updates"),
  queuePendingUpdate: (update) => idbPut("pending_updates", update),
  removePendingUpdate: (id) => idbDelete("pending_updates", id)
};
