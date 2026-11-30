import React, { useEffect, useMemo, useState } from "react";

interface ProductThumbnailProps {
  barcode: string;
  imageUrl: string | null | undefined;
  displayName: string;
  categorySlug?: string | null;
  onZoom?: (src: string, title: string, barcode: string) => void;
}

type IconKind =
  | "milk"
  | "dairy"
  | "eggs"
  | "bakery"
  | "grains"
  | "pantry"
  | "coffee"
  | "meat"
  | "produce"
  | "drinks"
  | "cleaning"
  | "generic";

function inferIconKind(displayName: string, categorySlug?: string | null): IconKind {
  const slug = (categorySlug || "").toLowerCase();
  const txt = displayName.toLowerCase();

  if (
    slug.includes("clean") ||
    /(סבון|שמפו|מרכך|כביסה|אקונומיקה|מגבונים|נייר טואלט|נוזל כלים|מדיח|קרם|תחליב)/.test(txt)
  ) {
    return "cleaning";
  }
  if (slug.includes("egg") || /(ביצים|ביצי חופש|תבנית ביצ)/.test(txt)) {
    return "eggs";
  }
  if (
    slug.includes("milk") ||
    (/(חלב|שוקו|ריוויון|רוויון)/.test(txt) && !/(שוקולד חלב|חלב קוקוס)/.test(txt))
  ) {
    return "milk";
  }
  if (
    slug.includes("dairy") ||
    slug.includes("cheese") ||
    /(קוטג|גבינ|יוגורט|מעדן|שמנת|חמאה|לבנה|מוצרלה|עמק|גאודה|קשקבל|בולגרית)/.test(txt)
  ) {
    return "dairy";
  }
  if (
    slug.includes("bread") ||
    slug.includes("bakery") ||
    /(לחם|פיתות|פיתה|לחמני|חלה|בגט|טורטי|קרקר|פריכיות)/.test(txt)
  ) {
    return "bakery";
  }
  if (
    slug.includes("meat") ||
    slug.includes("poultry") ||
    slug.includes("fish") ||
    /(עוף|בשר|בקר|הודו|שניצל|נקניק|קבב|המבורגר|סלמון|פילה דג|אמנון|דניס)/.test(txt)
  ) {
    return "meat";
  }
  if (
    slug.includes("grain") ||
    slug.includes("pasta") ||
    slug.includes("rice") ||
    /(אורז|פסטה|ספגטי|אטריות|פתיתים|שיבולת שועל|קוואקר|קוסקוס|בורגול|קמח|קורנפלקס)/.test(txt)
  ) {
    return "grains";
  }
  if (
    slug.includes("coffee") ||
    slug.includes("spice") ||
    /(קפה|תה |תיון|קפסולות|מלח |מלח ים|פלפל שחור|פפריקה|כמון|כורכום|תבלין|סוכר)/.test(txt)
  ) {
    return "coffee";
  }
  if (
    slug.includes("oil") ||
    slug.includes("canned") ||
    slug.includes("spread") ||
    /(שמן זית|שמן קנולה|שמן חמניות|טחינה|חומוס|רסק|טונה|סרדינים|תירס|מלפפון חמוץ|זיתים|מיונז|קטשופ|דבש|ריבה|סילאן)/.test(
      txt
    )
  ) {
    return "pantry";
  }
  if (
    slug.includes("produce") ||
    /(מלפפון|עגבנ|בצל|שום|תפוח|בננ|לימון|גזר|פלפל|חסה|אבוקדו|תפו"א|תפוא)/.test(txt)
  ) {
    return "produce";
  }
  if (slug.includes("drink") || /(מים מינרל|משקה|מיץ|קולה|סודה|בירה|יין|נקטר)/.test(txt)) {
    return "drinks";
  }
  return "generic";
}

const ICON_STYLES: Record<IconKind, { box: string; label: string; svg: React.ReactNode }> = {
  milk: {
    box: "bg-sky-50 text-sky-600 border-sky-200",
    label: "מוצרי חלב",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M9 3h6l2 4v13a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V7l2-4Z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M7 7h10M10 3v4m4-4v4" />
      </svg>
    ),
  },
  dairy: {
    box: "bg-indigo-50 text-indigo-600 border-indigo-200",
    label: "גבינות ומעדנים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M3 11l9-6 9 6v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-7Z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M3 11h18" />
        <circle cx="9" cy="15.5" r="1.2" fill="currentColor" />
        <circle cx="14.5" cy="15" r="1" fill="currentColor" />
      </svg>
    ),
  },
  eggs: {
    box: "bg-amber-50 text-amber-600 border-amber-200",
    label: "ביצים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          d="M12 3.5C8.5 3.5 6 8.6 6 13.2A6 6 0 0 0 18 13.2C18 8.6 15.5 3.5 12 3.5Z"
        />
      </svg>
    ),
  },
  bakery: {
    box: "bg-orange-50 text-orange-600 border-orange-200",
    label: "לחם ומאפים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          d="M5 11a4 4 0 0 1 2-7.4A8.5 8.5 0 0 1 17 3.6 4 4 0 0 1 19 11v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7Z"
        />
        <path strokeLinecap="round" d="M9.5 11v5M14.5 11v5" />
      </svg>
    ),
  },
  grains: {
    box: "bg-yellow-50 text-yellow-700 border-yellow-200",
    label: "דגנים ופסטה",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M4 13h16a8 8 0 0 1-16 0Z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M8 9c1-2 3-2 4 0s3 2 4 0M9 20h6" />
      </svg>
    ),
  },
  pantry: {
    box: "bg-emerald-50 text-emerald-700 border-emerald-200",
    label: "מזווה ושימורים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <rect x="6" y="6" width="12" height="14" rx="2.5" />
        <path strokeLinecap="round" d="M8 3.5h8M6 11h12M6 15.5h12" />
      </svg>
    ),
  },
  coffee: {
    box: "bg-stone-100 text-stone-700 border-stone-300",
    label: "קפה ותבלינים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M5 9h11v5a5.5 5.5 0 0 1-11 0V9Z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M16 10h2a2 2 0 0 1 0 4h-2M4 20h13" />
        <path strokeLinecap="round" d="M8.5 4.5v2M12.5 4.5v2" />
      </svg>
    ),
  },
  meat: {
    box: "bg-rose-50 text-rose-600 border-rose-200",
    label: "בשר ודגים",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          d="M15.5 5.5a5 5 0 0 0-7 7L5 16l3 3 3.5-3.5a5 5 0 0 0 4-10Z"
        />
        <circle cx="14" cy="9" r="1.3" />
      </svg>
    ),
  },
  produce: {
    box: "bg-green-50 text-green-600 border-green-200",
    label: "פירות וירקות",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path
          strokeLinecap="round"
          strokeLinejoin="round"
          d="M12 7c-3.5-1.5-7 .8-7 5.2 0 4.6 3.5 8.3 7 8.3s7-3.7 7-8.3C19 7.8 15.5 5.5 12 7Z"
        />
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 7c0-2.2 1.5-3.5 3.5-3.5" />
      </svg>
    ),
  },
  drinks: {
    box: "bg-cyan-50 text-cyan-600 border-cyan-200",
    label: "משקאות",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M10 3h4v3l2 3v10a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2V9l2-3V3Z" />
        <path strokeLinecap="round" d="M8 13h8" />
      </svg>
    ),
  },
  cleaning: {
    box: "bg-teal-50 text-teal-600 border-teal-200",
    label: "ניקיון וטואלטיקה",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 3.5S6.5 10.2 6.5 14.5a5.5 5.5 0 0 0 11 0C17.5 10.2 12 3.5 12 3.5Z" />
      </svg>
    ),
  },
  generic: {
    box: "bg-slate-50 text-slate-500 border-slate-200",
    label: "מוצר ארוז",
    svg: (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" className="w-11 h-11">
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3Z" />
        <path strokeLinecap="round" strokeLinejoin="round" d="M12 12l8-4.5M12 12v9M12 12L4 7.5" />
      </svg>
    ),
  },
};

export default function ProductThumbnail({
  barcode,
  imageUrl,
  displayName,
  categorySlug,
  onZoom,
}: ProductThumbnailProps) {
  // Deterministic studio packshot waterfall (Option B) -> falls back to Category SVG Icon (Option C)
  const candidates = useMemo(() => {
    const list: string[] = [];
    if (imageUrl && !imageUrl.includes("openfoodfacts.org")) {
      list.push(imageUrl);
    }
    if (/^\d{8,13}$/.test(barcode)) {
      const rl = `https://img.rami-levy.co.il/product/${barcode}/large.jpg`;
      const pz = `https://m.pricez.co.il/ProductPictures/${barcode}.jpg`;
      if (!list.includes(rl)) list.push(rl);
      if (!list.includes(pz)) list.push(pz);
    }
    return list;
  }, [barcode, imageUrl]);

  const [candidateIdx, setCandidateIdx] = useState(0);

  useEffect(() => {
    setCandidateIdx(0);
  }, [candidates]);

  const activeSrc = candidateIdx < candidates.length ? candidates[candidateIdx] : null;

  if (activeSrc) {
    return (
      <button
        type="button"
        onClick={() => onZoom?.(activeSrc, displayName, barcode)}
        title="לחצו להגדלת תמונת המוצר"
        aria-label={`הגדלת תמונה עבור ${displayName}`}
        className="group relative w-24 h-24 sm:w-28 sm:h-28 rounded-2xl border border-slate-200 bg-white overflow-hidden shrink-0 flex items-center justify-center p-2 shadow-sm hover:border-blue-400 transition cursor-zoom-in"
      >
        <img
          src={activeSrc}
          alt={displayName}
          loading="lazy"
          referrerPolicy="no-referrer"
          onError={() => setCandidateIdx((prev) => prev + 1)}
          className="w-full h-full object-contain group-hover:scale-105 transition-transform duration-150"
        />
      </button>
    );
  }

  const kind = inferIconKind(displayName, categorySlug);
  const style = ICON_STYLES[kind];

  return (
    <div
      role="img"
      aria-label={style.label}
      title={style.label}
      className={`w-24 h-24 sm:w-28 sm:h-28 rounded-2xl border shrink-0 flex flex-col items-center justify-center gap-1 p-2 text-center ${style.box}`}
    >
      {style.svg}
      <span className="text-[11px] font-semibold leading-tight opacity-85">{style.label}</span>
    </div>
  );
}
