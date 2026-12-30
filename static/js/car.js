// Back returns to the filtered car list when staff came from it. The link itself is the full list.
const back = document.getElementById("back");
if (document.referrer) {
  const previous = new URL(document.referrer);
  const list = new URL(back.href);
  if (previous.origin === list.origin && previous.pathname === list.pathname) {
    back.href = previous.href;
  }
}

// A small photo shows large, with its own caption.
const photo = document.getElementById("main-photo");
const caption = document.getElementById("photo-caption");
const picks = document.querySelectorAll(".photo-picks button");
for (const pick of picks) {
  pick.addEventListener("click", () => {
    photo.src = pick.dataset.src;
    photo.alt = pick.dataset.alt;
    caption.textContent = pick.dataset.caption;
    for (const other of picks) {
      other.setAttribute("aria-pressed", other === pick);
    }
  });
}
