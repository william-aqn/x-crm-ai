(() => {
  const fileInput = document.getElementById("file");
  const status = document.getElementById("status");
  const token = location.hash.slice(1);
  history.replaceState(null, "", location.pathname + location.search);
  if (!/^[a-zA-Z0-9_-]{43}$/.test(token)) {
    fileInput.disabled = true;
    status.textContent = status.dataset.error;
    return;
  }
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    if (!file) return;
    const workbook = fileInput.dataset.workbook === "1";
    if (!file.size || file.size > (workbook ? 32 : 8) * 1024 * 1024 || (workbook && !/\.xlsx$/i.test(file.name))) {
      status.textContent = status.dataset.size;
      return;
    }
    fileInput.disabled = true;
    status.textContent = status.dataset.busy;
    try {
      const response = await fetch(workbook ? "/paseo/workbook-upload" : "/paseo/attachment-upload", {
        method: "POST", credentials: "omit", redirect: "error", referrerPolicy: "no-referrer",
        headers: {Authorization: "Upload " + token, "X-Filename": encodeURIComponent(file.name),
                  "Content-Type": "application/octet-stream"}, body: file,
      });
      if (!response.ok) throw Error();
      status.textContent = status.dataset.done;
    } catch {
      status.textContent = status.dataset.error;
      fileInput.disabled = false;
    }
  });
})();
