// The setup link CarolSync prints ends in #code=XXXX-...: fill it in and sign in. The part after #
// never leaves the browser, so the code does not reach server or proxy logs.
(function () {
  var m = /[#&]code=([A-Za-z0-9-]{16,128})/.exec(window.location.hash);
  if (!m) return;
  var input = document.getElementById("token");
  input.value = m[1];
  history.replaceState(null, "", window.location.pathname + window.location.search);
  input.form.submit();
})();
