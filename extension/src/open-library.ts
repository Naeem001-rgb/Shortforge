/** The OS handler verifies the engine, OS account, build and selected workspace. */
export const DESKTOP_URL = "shortforge://library";

export function bindLibraryLink(
  link: HTMLAnchorElement,
  hint: HTMLElement,
  clearError: () => void,
) {
  link.href = DESKTOP_URL;
  link.addEventListener("click", () => {
    clearError();
    hint.textContent =
      "Choose Open ShortForge if Chrome asks. If the library stays closed, install the ShortForge desktop app and choose Library again.";
    hint.hidden = false;
    // Leave the browser's original, user-activated link navigation intact.
  });
}
