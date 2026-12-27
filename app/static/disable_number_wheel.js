/**
 * منع عجلة الفأرة من تغيير قيمة حقول type=number أثناء التركيز.
 * الكتابة اليدوية والأسهم تبقى متاحة.
 */
(function () {
  function isNumberInput(el) {
    return (
      el instanceof HTMLInputElement &&
      el.type === "number" &&
      !el.disabled &&
      !el.readOnly
    );
  }

  document.addEventListener(
    "wheel",
    function (ev) {
      var t = ev.target;
      if (!isNumberInput(t)) return;
      if (document.activeElement !== t) return;
      ev.preventDefault();
    },
    { passive: false, capture: true }
  );
})();
