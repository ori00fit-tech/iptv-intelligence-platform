document.querySelector("#loginForm").onsubmit = async e => {
  e.preventDefault();
  const fd = new FormData(e.target), err = document.querySelector("#loginError");
  err.textContent = "";
  try {
    const r = await fetch("/api/auth/login", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: fd.get("pin"), device_name: fd.get("device_name")})});
    if (r.ok) { location.replace("/"); return; }
    err.textContent = (await r.json()).detail || "Pairing failed.";
  } catch { err.textContent = "Cannot reach the app. Is it still running?"; }
};
