"use client";

import { useSyncExternalStore } from "react";
import { Moon, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import { themeStorageKey } from "@/lib/theme";

function isDark() {
  return document.documentElement.classList.contains("dark");
}

function isDarkOnServer() {
  return true;
}

function subscribe(notify: () => void) {
  const root = document.documentElement;
  const observer = new MutationObserver(notify);
  observer.observe(root, { attributes: true, attributeFilter: ["class"] });

  function syncPreference(event: StorageEvent) {
    if (event.storageArea === window.localStorage && (event.key === themeStorageKey || event.key === null)) {
      root.classList.toggle("dark", event.newValue !== "light");
    }
  }

  window.addEventListener("storage", syncPreference);
  return () => {
    observer.disconnect();
    window.removeEventListener("storage", syncPreference);
  };
}

function toggleTheme() {
  const dark = document.documentElement.classList.toggle("dark");
  try {
    window.localStorage.setItem(themeStorageKey, dark ? "dark" : "light");
  } catch {
    // The current tab still switches themes when browser storage is unavailable.
  }
}

export function ThemeToggle() {
  const dark = useSyncExternalStore(subscribe, isDark, isDarkOnServer);
  const label = dark ? "Switch to light mode" : "Switch to dark mode";
  const Icon = dark ? Sun : Moon;

  return (
    <Button type="button" variant="ghost" size="icon" className="text-muted-foreground"
      onClick={toggleTheme} aria-label={label} title={label}>
      <Icon aria-hidden="true" />
    </Button>
  );
}
