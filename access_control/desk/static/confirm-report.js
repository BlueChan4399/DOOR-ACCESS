const reportForm = document.getElementById("confirm-report");
reportForm.addEventListener("submit", (event) => {
  const button = reportForm.querySelector("button");
  if (button.disabled) {
    event.preventDefault();
    return;
  }
  button.disabled = true;
  button.textContent = "发送中…";
});
