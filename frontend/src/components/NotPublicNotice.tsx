import { useEffect } from "react";

/**
 * Entwickler-API ist vorerst versteckt (Entscheidung 2026-11-30, siehe
 * API_TODO.md). Die Seiten /developers und /api-pricing bleiben per
 * direktem Link erreichbar, zeigen aber diesen Hinweis und setzen
 * ``noindex`` — zusätzlich schickt der Server für diese Pfade den
 * Header ``X-Robots-Tag: noindex`` (greift auch ohne JavaScript).
 */
export function NotPublicNotice() {
  useEffect(() => {
    const meta = document.createElement("meta");
    meta.name = "robots";
    meta.content = "noindex, nofollow";
    document.head.appendChild(meta);
    return () => {
      document.head.removeChild(meta);
    };
  }, []);

  return (
    <div
      role="status"
      className="border-b border-amber-300 bg-amber-50 px-6 py-3 text-center text-sm font-medium text-amber-900"
    >
      In Vorbereitung – derzeit nicht öffentlich verfügbar
    </div>
  );
}
