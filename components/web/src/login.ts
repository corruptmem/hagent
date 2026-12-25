import { appUrl } from "./base";

/** The page navigation, in an object so that a test can replace it. */
export const navigation = {
  open: (url: string) => {
    window.location.assign(url);
  },
};

let leaving = false;
// The browser can show the old page again after "Back".
window.addEventListener("pageshow", () => {
  leaving = false;
});

/**
 * Open the login page of the app (TASK-267.1). The app opens this screen
 * again after the login. Many requests can fail at the same time: only the
 * first one leaves the page.
 */
export function openLogin(): void {
  if (leaving) return;
  leaving = true;
  const { pathname, search } = window.location;
  const url = appUrl("api/login");
  url.searchParams.set("next", `${pathname}${search}`);
  navigation.open(url.toString());
}
