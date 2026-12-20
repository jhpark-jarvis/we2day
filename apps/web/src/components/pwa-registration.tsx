"use client";
import { useEffect } from "react";
export function PwaRegistration() {
  useEffect(() => {
    if (
      process.env.NODE_ENV !== "production" ||
      !window.isSecureContext ||
      !("serviceWorker" in navigator)
    )
      return;
    // A controlled navigation already performs the browser's update check.
    // Keep the install path and the explicit update action in settings.
    if (navigator.serviceWorker.controller?.scriptURL === new URL("/sw.js", location.href).href)
      return;
    navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).catch(() => {
      // The online application stays usable; settings offers an explicit retry.
    });
  }, []);
  return null;
}
