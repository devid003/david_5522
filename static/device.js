/* Device picker for login pages: PC/Laptop or Phone/Tablet.
   Choice is saved (localStorage + cookie) so the popup shows once;
   "Palitan device" reopens it. Applies html.device-pc / html.device-phone. */
(function () {
  var KEY = "devinity_device";
  var veil = document.getElementById("dvdev");
  var swap = document.getElementById("dvdev-swap");
  if (!veil || !swap) return;

  function saved() {
    try {
      var v = localStorage.getItem(KEY);
      if (v === "pc" || v === "phone") return v;
    } catch (e) {}
    var m = document.cookie.match(/(?:^|;\s*)devinity_device=(pc|phone)/);
    return m ? m[1] : "";
  }

  function save(v) {
    try { localStorage.setItem(KEY, v); } catch (e) {}
    document.cookie = KEY + "=" + v + ";path=/;max-age=31536000;SameSite=Lax" +
      (location.protocol === "https:" ? ";Secure" : "");
  }

  function apply(v) {
    var h = document.documentElement;
    h.classList.remove("device-pc", "device-phone");
    if (v) h.classList.add("device-" + v);
    swap.textContent = (v === "pc" ? "💻" : "📱") + " Palitan device";
  }

  function open() {
    veil.classList.add("open");
    document.body.style.overflow = "hidden";
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        veil.classList.add("shown");
        var cur = saved();
        var btn = veil.querySelector('[data-device="' + (cur || "pc") + '"]');
        if (btn) btn.focus();
      });
    });
  }

  function close(focusForm) {
    veil.classList.remove("shown");
    document.body.style.overflow = "";
    setTimeout(function () { veil.classList.remove("open"); }, 300);
    if (focusForm) {
      var inp = document.querySelector(
        'form input[name="username"], form input[name="password"]');
      if (inp) inp.focus();
    }
  }

  Array.prototype.forEach.call(veil.querySelectorAll("[data-device]"), function (b) {
    b.addEventListener("click", function () {
      var v = b.getAttribute("data-device");
      save(v);
      apply(v);
      close(true);
    });
  });

  swap.addEventListener("click", open);

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && veil.classList.contains("open") && saved()) close(false);
  });

  var v = saved();
  apply(v);
  if (!v) open();   // first time on this browser: choose once, then login
})();
