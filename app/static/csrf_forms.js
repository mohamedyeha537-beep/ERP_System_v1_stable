(function () {

  function csrfToken() {

    var meta = document.querySelector('meta[name="csrf-token"]');

    return (meta && meta.getAttribute("content")) || "";

  }



  function ensureFormToken(form) {

    if (!form || form.nodeName !== "FORM") return;

    var token = csrfToken();

    if (!token) return;

    var existing = form.querySelector('input[name="csrf_token"]');

    if (existing) {

      if (existing.value !== token) existing.value = token;

      return;

    }

    var input = document.createElement("input");

    input.type = "hidden";

    input.name = "csrf_token";

    input.value = token;

    form.appendChild(input);

  }



  function isPostForm(form) {

    if (!form || form.nodeName !== "FORM") return false;

    if (form.hasAttribute("hx-post") || form.hasAttribute("hx-put") ||

        form.hasAttribute("hx-patch") || form.hasAttribute("hx-delete")) {

      return true;

    }

    var method = (form.getAttribute("method") || "get").toLowerCase();

    return method === "post";

  }



  function injectAll(root) {

    var scope = root && root.querySelectorAll ? root : document;

    scope.querySelectorAll("form").forEach(function (form) {

      if (isPostForm(form)) ensureFormToken(form);

    });

  }



  // form.submit() البرمجي لا يُطلق حدث submit — نحقن CSRF قبل الإرسال الفعلي

  if (typeof HTMLFormElement !== "undefined" && HTMLFormElement.prototype.submit) {

    var nativeSubmit = HTMLFormElement.prototype.submit;

    HTMLFormElement.prototype.submit = function patchedSubmit() {

      if (isPostForm(this)) ensureFormToken(this);

      return nativeSubmit.call(this);

    };

  }



  function boot() {

    injectAll(document);

  }



  if (document.readyState === "loading") {

    document.addEventListener("DOMContentLoaded", boot);

  } else {

    boot();

  }



  // كل إرسال نموذج عادي (تسوية، طاولة، …) — حتى بعد استبدال HTMX للشريط الجانبي

  document.addEventListener(

    "submit",

    function (ev) {

      var form = ev.target;

      if (!isPostForm(form)) return;

      ensureFormToken(form);

    },

    true

  );



  document.body.addEventListener("htmx:configRequest", function (ev) {

    var token = csrfToken();

    if (!token || !ev.detail) return;

    ev.detail.headers = ev.detail.headers || {};

    ev.detail.headers["X-CSRF-Token"] = token;

    var elt = ev.detail.elt;

    if (elt && elt.closest) {

      var form = elt.closest("form");

      if (form) ensureFormToken(form);

    }

  });



  document.body.addEventListener("htmx:afterSwap", function (ev) {

    var target = ev.detail && ev.detail.target;

    if (target) injectAll(target);

  });



  document.body.addEventListener("htmx:afterSettle", function (ev) {

    var target = ev.detail && ev.detail.target;

    if (target) injectAll(target);

  });



  window.posEnsureCsrf = ensureFormToken;

  window.posCsrfToken = csrfToken;

})();


