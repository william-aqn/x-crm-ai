// Shared by the native plugin and the owner board. The password stays in this UI.
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.xcrmRelay = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  function pairing(domain, slot, password) {
    if (!/^[a-z0-9.-]+$/i.test(domain) || !Number.isInteger(slot.port) || slot.port < 17443 || slot.port > 17447 ||
        !/^[A-Za-z0-9_-]{6,128}$/.test(slot.server_id) || !/^[A-Za-z0-9+/]{43}=$/.test(slot.public_key) || !password)
      throw Error("relay_identity");
    const uri = "relay://" + domain + ":" + slot.port + "/" + slot.server_id +
      "?key=" + encodeURIComponent(slot.public_key) + "&ssl=true&security=protected&password=" + encodeURIComponent(password);
    return {uri:uri, qrUrl:"https://app.paseo.sh/#connect=" + encodeURIComponent(uri)};
  }
  function link(domain, slot, password) { return pairing(domain, slot, password).qrUrl; }
  return {link:link, pairing:pairing};
});
