// Shared by the share-target service worker and the foreground page.
const audioDrafts = (() => {
  const maxBytes = 128 * 1024 * 1024;
  const formats = {m4a:["audio/mp4","audio/x-m4a","audio/m4a"],mp3:["audio/mpeg","audio/mp3"],
    wav:["audio/wav","audio/x-wav","audio/wave","audio/vnd.wave"],"3gp":["video/3gpp","audio/3gpp","video/3gp"]};
  function format(file) {
    const name = file.name.toLowerCase(), ext = name.includes(".") ? name.split(".").pop() : "";
    if (Object.hasOwn(formats, ext)) return ext;
    return Object.keys(formats).find(key => formats[key].includes(file.type.toLowerCase()));
  }
  async function operation(mode, action) {
    const db = await new Promise((resolve,reject) => {
      const req = indexedDB.open("xcrm-audio-share",1);
      req.onupgradeneeded = () => req.result.createObjectStore("drafts",{keyPath:"id"});
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    try {
      return await new Promise((resolve,reject) => {
        const tx = db.transaction("drafts",mode), request = action(tx.objectStore("drafts"));
        tx.oncomplete = () => resolve(request.result);
        tx.onabort = tx.onerror = () => reject(tx.error);
      });
    } finally { db.close(); }
  }
  return {format, maxBytes, get:id=>operation("readonly",s=>s.get(id)), remove:id=>operation("readwrite",s=>s.delete(id)),
    async save(file) {
      if (!file || !format(file)) throw Error("format");
      if (!file.size || file.size > maxBytes) throw Error("size");
      const id = crypto.randomUUID();
      await operation("readwrite",s=>s.put({id,file,at:Date.now()}));
      return id;
    },
    prune:()=>operation("readwrite",s=>{
      const req=s.openCursor();
      req.onsuccess=()=>{const cursor=req.result;if(cursor){if(cursor.value.at<Date.now()-86400000)cursor.delete();cursor.continue();}};
      return req;
    })
  };
})();
