// The release builder stamps the local dashboard and Scout's bundled copy.
export function installation(
  root: Pick<HTMLElement, "dataset"> = document.documentElement,
) {
  const installed = root.dataset.shortforgeDesktop === "1";
  const id = root.dataset.shortforgeScoutId || "";
  const scoutStoreUrl =
    installed && /^[a-p]{32}$/.test(id)
      ? `https://chromewebstore.google.com/detail/${id}`
      : null;
  return { installed, scoutStoreUrl };
}
