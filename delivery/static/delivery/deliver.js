// The delivery page: makes the photo small before it is sent and marks the place.
const MAX_SIDE = 1600;
const photo = document.getElementById("id_photo");
const preview = document.getElementById("preview");

// The form waits until the photo is small, the original may be over the limit.
photo.addEventListener("change", async () => {
  const button = photo.form.querySelector(".bar button");
  button.disabled = true;
  try {
    await prepare();
  } finally {
    button.disabled = false;
  }
});

async function prepare() {
  const [file] = photo.files;
  const text = document.getElementById("photo-text");
  preview.hidden = true;
  text.textContent = file ? "Переснять" : "Сделать фото";
  if (!file) return;
  let picture;
  try {
    picture = await createImageBitmap(file);
  } catch {
    // the browser cannot open the file, the server will explain what is wrong
    return;
  }
  const scale = Math.min(1, MAX_SIDE / Math.max(picture.width, picture.height));
  preview.width = Math.round(picture.width * scale);
  preview.height = Math.round(picture.height * scale);
  preview.getContext("2d").drawImage(picture, 0, 0, preview.width, preview.height);
  preview.hidden = false;
  const small = await new Promise((resolve) => preview.toBlob(resolve, "image/jpeg", 0.85));
  // another photo may have been taken meanwhile
  if (!small || photo.files[0] !== file) return;
  const files = new DataTransfer();
  files.items.add(new File([small], "photo.jpg", { type: "image/jpeg" }));
  photo.files = files.files;
}

// The place is followed while the page is open, so the form sends the latest one.
navigator.geolocation?.watchPosition(
  ({ coords }) => {
    document.getElementById("id_latitude").value = coords.latitude.toFixed(6);
    document.getElementById("id_longitude").value = coords.longitude.toFixed(6);
    document.getElementById("place-text").textContent = "Место отмечено";
  },
  (error) => {
    console.warn("No geolocation:", error.message);
    if (error.code !== error.PERMISSION_DENIED) return;
    document.getElementById("place-text").textContent =
      "Телефон не дал доступ к месту. Его можно разрешить в настройках, вручить можно и без него";
  },
  { enableHighAccuracy: true, maximumAge: 10000 },
);
