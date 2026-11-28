import type { Metadata } from "next";
import { themeStorageKey } from "@/lib/theme";
import "./globals.css";
import "./translation.css";

const initializeTheme = `try {
  if (localStorage.getItem(${JSON.stringify(themeStorageKey)}) === "light") {
    document.documentElement.classList.remove("dark");
  }
} catch {}`;

export const metadata: Metadata = {
  title: "Image Translate",
  description: "Translate text in images with the local batch translator.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className="dark antialiased" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: initializeTheme }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
