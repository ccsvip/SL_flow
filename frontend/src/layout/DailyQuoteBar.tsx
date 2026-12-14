import React, { useEffect, useState } from "react";

import { http } from "@/api/http";

interface DailyQuote {
  content: string | null;
  quote_date: string | null;
  fetched_at: string | null;
}

/** Top marquee bar showing today's daily quote (fetched server-side). */
export default function DailyQuoteBar() {
  const [content, setContent] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    http
      .get<DailyQuote>("/daily-quote")
      .then((resp) => {
        if (!cancelled && resp.data?.content) {
          setContent(resp.data.content);
        }
      })
      .catch(() => {
        // No quote available: keep the bar hidden.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (!content) return null;

  return (
    <div className="slf-daily-quote-bar" aria-label="每日文案">
      <div className="slf-daily-quote-track">
        <span className="slf-daily-quote-text">{content}</span>
        <span className="slf-daily-quote-text" aria-hidden="true">
          {content}
        </span>
      </div>
    </div>
  );
}
