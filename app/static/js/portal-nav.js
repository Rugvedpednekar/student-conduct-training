const navigation = document.getElementById("sidebar");
const navigationToggle = document.getElementById("nav-toggle");

function setNavigation(open, returnFocus = false) {
  navigation.classList.toggle("open", open);
  navigationToggle.setAttribute("aria-expanded", String(open));
  if (open) navigation.querySelector("a[aria-current='page'], a")?.focus();
  if (returnFocus) navigationToggle.focus();
}

navigationToggle.addEventListener("click", () => {
  setNavigation(!navigation.classList.contains("open"));
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && navigation.classList.contains("open")) {
    setNavigation(false, true);
  }
});

document.addEventListener("click", (event) => {
  if (!navigation.contains(event.target) && !navigationToggle.contains(event.target)) {
    setNavigation(false);
  }
});

document.addEventListener("focusin", (event) => {
  if (!navigation.contains(event.target) && !navigationToggle.contains(event.target)) {
    setNavigation(false);
  }
});
