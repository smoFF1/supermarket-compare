import React, { useCallback, useEffect, useRef, useState } from "react";
import ProductThumbnail from "./ProductThumbnail";

interface CityCentroid {
  city_he: string;
  lat: number;
  lng: number;
}

interface NearbyStore {
  store_id: number;
  chain_name_he: string;
  sub_chain_id: string;
  sub_chain_name: string | null;
  store_code: string;
  name: string;
  address_raw: string | null;
  city: string | null;
  match_quality?: string | null;
  distance_km: number | null;
  last_synced_at: string | null;
  stale: boolean;
}

interface StorePromoItem {
  promo_id: string;
  description: string;
  is_club_only: boolean;
  ends_at: string | null;
}

interface StorePriceOffer {
  store_id: number;
  chain_name_he: string;
  sub_chain_id: string | null;
  sub_chain_name: string | null;
  store_code: string;
  store_name: string;
  address_raw: string | null;
  city: string | null;
  match_quality?: string | null;
  distance_km: number | null;
  price: string;
  price_per_100: string | null;
  price_per_unit: string | null;
  has_promo: boolean;
  has_club_promo: boolean;
  promo_description: string | null;
  promotions?: StorePromoItem[];
  stale: boolean;
}

interface ProductItem {
  barcode: string;
  display_name: string;
  manufacturer: string | null;
  image_url?: string | null;
  has_local_image?: boolean;
  image_checked?: boolean;
  category_slug?: string | null;
  normalized_amount: string | null;
  normalized_unit: string | null;
  pack_count: number;
  size_conflict?: boolean;
  price_ratio_suspect?: boolean;
  store_prices: StorePriceOffer[];
}

interface ChainFreshness {
  chain_id: string;
  name_he: string;
  threshold_hours: number;
  last_successful_run: string | null;
  last_promo_run?: string | null;
  last_stores_run?: string | null;
  tracked_stores_count: number;
  stores_without_data?: number;
  fresh_stores_count: number;
  is_stale: boolean;
  is_promo_stale?: boolean;
}

interface FreshnessInfo {
  total_tracked_stores: number;
  stores_without_data?: number;
  chains: ChainFreshness[];
}

function formatRelativeTime(iso: string | null): string {
  if (!iso) return "טרם עודכן";
  const diffMin = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (diffMin < 60) return `לפני ${diffMin} דק׳`;
  const diffHours = Math.round(diffMin / 60);
  if (diffHours < 48) return `לפני ${diffHours} שע׳`;
  return `לפני ${Math.round(diffHours / 24)} ימים`;
}

function formatChainAndFormat(chainHe: string, subChainHe: string | null): string {
  if (subChainHe && subChainHe !== chainHe) {
    return `${chainHe} (${subChainHe})`;
  }
  return chainHe;
}

function formatUnitLabel(amount: string | null, unit: string | null, packCount: number): string {
  if (!amount || !unit) return "";
  const num = Number(amount);
  if (unit === "g") {
    return num >= 1000 ? `${(num / 1000).toFixed(num % 1000 === 0 ? 0 : 2)} ק"ג` : `${num} גרם`;
  }
  if (unit === "ml") {
    return num >= 1000 ? `${(num / 1000).toFixed(num % 1000 === 0 ? 0 : 2)} ליטר` : `${num} מ"ל`;
  }
  return `${packCount} יח׳`;
}

function buildPromoList(sp: StorePriceOffer): StorePromoItem[] {
  if (sp.promotions && sp.promotions.length > 0) {
    return sp.promotions;
  }
  const fallback: StorePromoItem[] = [];
  if (sp.has_promo) {
    fallback.push({
      promo_id: "general",
      description: sp.promo_description || "יש מבצע בסניף",
      is_club_only: false,
      ends_at: null,
    });
  }
  if (sp.has_club_promo) {
    fallback.push({
      promo_id: "club",
      description: !sp.has_promo && sp.promo_description ? sp.promo_description : "מבצע מועדון",
      is_club_only: true,
      ends_at: null,
    });
  }
  return fallback;
}

export default function App() {
  const [cities, setCities] = useState<CityCentroid[]>([]);
  const [selectedCity, setSelectedCity] = useState<string>("חולון");
  const [coords, setCoords] = useState<{ lat: number; lng: number }>({ lat: 32.0158, lng: 34.7874 });
  const [radiusKm, setRadiusKm] = useState<number>(5);
  const [nearbyStores, setNearbyStores] = useState<NearbyStore[]>([]);
  const [freshness, setFreshness] = useState<FreshnessInfo | null>(null);

  const [query, setQuery] = useState<string>("חלב");
  const [products, setProducts] = useState<ProductItem[]>([]);
  const [loading, setLoading] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [initError, setInitError] = useState<string | null>(null);
  const [storesError, setStoresError] = useState<string | null>(null);
  const [geoError, setGeoError] = useState<string | null>(null);

  // Circled (!) promo indicator state: hover shows while over (!), click pins open until toggled/closed
  const [hoveredPromoKey, setHoveredPromoKey] = useState<string | null>(null);
  const [pinnedPromoKey, setPinnedPromoKey] = useState<string | null>(null);
  const [zoomImage, setZoomImage] = useState<{ src: string; title: string; barcode: string } | null>(null);
  const searchSeqRef = useRef<number>(0);
  const searchAbortRef = useRef<AbortController | null>(null);
  const storesAbortRef = useRef<AbortController | null>(null);
  const initialCityLoadedRef = useRef<boolean>(false);

  useEffect(() => {
    const handleOutsideClick = () => setPinnedPromoKey(null);
    const handleKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setPinnedPromoKey(null);
        setHoveredPromoKey(null);
        setZoomImage(null);
      }
    };
    document.addEventListener("click", handleOutsideClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("click", handleOutsideClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, []);

  const loadInitData = useCallback(async () => {
    setInitError(null);
    try {
      const [citiesRes, freshRes] = await Promise.all([
        fetch("/api/v1/cities"),
        fetch("/api/v1/system/freshness"),
      ]);
      if (!citiesRes.ok || !freshRes.ok) {
        throw new Error("שגיאה בטעינת נתוני אתחול מהשרת");
      }
      const citiesData: CityCentroid[] = await citiesRes.json();
      const freshData: FreshnessInfo = await freshRes.json();
      setCities(citiesData);
      setFreshness(freshData);
      if (!initialCityLoadedRef.current) {
        const holon = citiesData.find((c) => c.city_he === "חולון");
        if (holon) setCoords({ lat: holon.lat, lng: holon.lng });
        initialCityLoadedRef.current = true;
      }
    } catch {
      setInitError("לא ניתן לטעון את נתוני המערכת מהשרת כרגע. בדקו שהשרת פעיל ונסו שוב.");
    }
  }, []);

  useEffect(() => {
    void loadInitData();
  }, [loadInitData]);

  const loadNearbyStores = useCallback(
    async (targetCoords: { lat: number; lng: number }, targetRadiusKm: number) => {
      storesAbortRef.current?.abort();
      const controller = new AbortController();
      storesAbortRef.current = controller;
      setStoresError(null);
      try {
        const params = new URLSearchParams({ radius_km: String(targetRadiusKm) });
        const res = await fetch(`/api/v1/stores/nearby?${params.toString()}`, {
          headers: {
            "X-User-Lat": String(targetCoords.lat),
            "X-User-Lng": String(targetCoords.lng),
          },
          signal: controller.signal,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data: NearbyStore[] = await res.json();
        setNearbyStores(data);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setStoresError("לא ניתן לטעון את רשימת הסניפים הקרובים מהשרת כרגע.");
      }
    },
    []
  );

  useEffect(() => {
    void loadNearbyStores(coords, radiusKm);
    return () => storesAbortRef.current?.abort();
  }, [coords, radiusKm, loadNearbyStores]);

  const runSearch = async (searchQuery: string) => {
    const trimmed = searchQuery.trim();
    if (!trimmed) {
      searchAbortRef.current?.abort();
      setProducts([]);
      setLoading(false);
      return;
    }
    searchAbortRef.current?.abort();
    const controller = new AbortController();
    searchAbortRef.current = controller;

    const seq = ++searchSeqRef.current;
    setLoading(true);
    setErrorMsg(null);
    setPinnedPromoKey(null);
    setHoveredPromoKey(null);
    try {
      const params = new URLSearchParams({
        q: trimmed,
        limit: "30",
        radius_km: String(radiusKm),
      });
      const res = await fetch(`/api/v1/products/search?${params.toString()}`, {
        headers: {
          "X-User-Lat": String(coords.lat),
          "X-User-Lng": String(coords.lng),
        },
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`שגיאת שרת (${res.status})`);
      const data = await res.json();
      const items: ProductItem[] = data.products || [];
      if (seq !== searchSeqRef.current) return;
      setProducts(items);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      if (seq === searchSeqRef.current) {
        setErrorMsg(err instanceof Error ? err.message : "שגיאה בחיפוש מוצרים");
      }
    } finally {
      if (seq === searchSeqRef.current) {
        setLoading(false);
      }
    }
  };

  useEffect(() => {
    void runSearch(query);
    return () => searchAbortRef.current?.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [coords, radiusKm]);

  const handleCityChange = (cityName: string) => {
    setGeoError(null);
    setSelectedCity(cityName);
    const found = cities.find((c) => c.city_he === cityName);
    if (found) setCoords({ lat: found.lat, lng: found.lng });
  };

  const handleUseBrowserGeo = () => {
    setGeoError(null);
    if (!navigator.geolocation) {
      setGeoError("הדפדפן אינו תומך באיתור מיקום אוטומטי — בחרו יישוב מהרשימה.");
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setGeoError(null);
        setSelectedCity("המיקום שלי");
        setCoords({ lat: pos.coords.latitude, lng: pos.coords.longitude });
      },
      () => {
        setGeoError("לא ניתן לקבל מיקום מהדפדפן (הרשאה נדחתה או תם הזמן) — ניתן לבחור יישוב מהרשימה.");
      },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 60000 }
    );
  };

  const staleChains = freshness?.chains.filter((c) => c.is_stale) ?? [];
  const sortedSyncs = (freshness?.chains ?? [])
    .map((c) => c.last_successful_run)
    .filter((v): v is string => Boolean(v))
    .sort();
  const latestSync = sortedSyncs.length > 0 ? sortedSyncs[sortedSyncs.length - 1] : null;

  return (
    <div className="min-h-screen flex flex-col max-w-3xl mx-auto px-4 py-5">
      {initError && (
        <div
          role="alert"
          className="mb-4 rounded-2xl bg-red-50 border border-red-300 p-4 text-sm text-red-900 shadow-sm flex items-center justify-between gap-3"
        >
          <span>{initError}</span>
          <button
            type="button"
            onClick={() => void loadInitData()}
            className="shrink-0 rounded-lg bg-red-800 hover:bg-red-900 text-white px-3 py-1.5 text-xs font-semibold transition"
          >
            נסה שוב
          </button>
        </div>
      )}

      {staleChains.length > 0 && (
        <div
          role="alert"
          className="mb-4 rounded-2xl bg-amber-50 border border-amber-300 p-4 text-sm text-amber-950 shadow-sm"
        >
          <div className="font-bold mb-1">אזהרה: נתוני מחירים לא עדכניים בחלק מהרשתות</div>
          <p className="text-xs leading-relaxed">
            הרשתות הבאות חרגו מסף הרעננות ({staleChains[0].threshold_hours} שעות):{" "}
            <span className="font-semibold">
              {staleChains
                .map((c) => `${c.name_he} (${formatRelativeTime(c.last_successful_run)})`)
                .join(" · ")}
            </span>
            . המחירים המוצגים עבורן מבוססים על הקליטה האחרונה שזמינה במערכת.
          </p>
        </div>
      )}

      <header className="bg-white rounded-2xl shadow-sm border border-slate-200 p-4 mb-4">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h1 className="text-xl font-bold text-slate-900">השוואת מחירי סופרמרקטים</h1>
          <span className="text-xs font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 px-3 py-1 rounded-full">
            {nearbyStores.length} סניפים בטווח · עודכן {formatRelativeTime(latestSync)}
          </span>
        </div>

        {freshness && freshness.chains.length > 0 && (
          <div className="flex flex-wrap gap-1.5 mb-3 text-xs">
            {freshness.chains.map((ch) => {
              const withoutData = ch.stores_without_data ?? 0;
              const syncedStores = Math.max(0, ch.tracked_stores_count - withoutData);
              return (
                <span
                  key={ch.chain_id}
                  title={
                    withoutData > 0
                      ? `${withoutData} סניפים במעקב טרם פרסמו קובץ מחירים ואינם נספרים`
                      : undefined
                  }
                  className={
                    ch.is_stale
                      ? "bg-amber-100 text-amber-900 border border-amber-300 px-2.5 py-0.5 rounded-full"
                      : "bg-slate-100 text-slate-700 border border-slate-200 px-2.5 py-0.5 rounded-full"
                  }
                >
                  {ch.name_he}: {ch.fresh_stores_count}/{syncedStores} סניפים ·{" "}
                  {formatRelativeTime(ch.last_successful_run)}
                </span>
              );
            })}
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
          <div>
            <label htmlFor="city-select" className="block text-xs font-semibold text-slate-600 mb-1">
              יישוב / אזור חיפוש
            </label>
            <select
              id="city-select"
              value={selectedCity}
              onChange={(e) => handleCityChange(e.target.value)}
              className="w-full min-h-11 rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-600"
            >
              {selectedCity === "המיקום שלי" && <option value="המיקום שלי">המיקום שלי (GPS)</option>}
              {cities.map((c) => (
                <option key={c.city_he} value={c.city_he}>
                  {c.city_he}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label htmlFor="radius-range" className="block text-xs font-semibold text-slate-600 mb-1">
              רדיוס מרחק (קו אווירי): {radiusKm} ק"מ
            </label>
            <input
              id="radius-range"
              type="range"
              min={1}
              max={15}
              value={radiusKm}
              onChange={(e) => setRadiusKm(Number(e.target.value))}
              className="w-full min-h-11 accent-blue-600"
            />
          </div>

          <button
            type="button"
            onClick={handleUseBrowserGeo}
            className="min-h-11 rounded-xl border border-slate-300 bg-slate-100 hover:bg-slate-200 px-3 py-2 text-sm font-medium text-slate-800 transition"
          >
            שימוש במיקום הנוכחי
          </button>
        </div>

        {geoError && (
          <div role="alert" className="mt-3 rounded-xl bg-red-50 border border-red-200 p-2.5 text-xs text-red-800">
            {geoError}
          </div>
        )}

        {storesError ? (
          <div
            role="alert"
            className="mt-3 rounded-xl bg-red-50 border border-red-200 p-3 text-xs text-red-900 flex items-center justify-between gap-2"
          >
            <span>{storesError}</span>
            <button
              type="button"
              onClick={() => void loadNearbyStores(coords, radiusKm)}
              className="shrink-0 rounded-lg bg-red-800 hover:bg-red-900 text-white px-3 py-1.5 font-medium transition"
            >
              נסה שוב
            </button>
          </div>
        ) : nearbyStores.length === 0 ? (
          <div className="mt-3 rounded-xl bg-amber-50 border border-amber-200 p-3 text-xs text-amber-900 flex items-center justify-between gap-2">
            <span>
              לא נמצאו סניפים במעקב בטווח של {radiusKm} ק"מ מ{selectedCity}. בגרסה v1 הנתונים מכסים את חולון והערים הסמוכות.
            </span>
            <button
              type="button"
              onClick={() => {
                handleCityChange("חולון");
                setRadiusKm(5);
              }}
              className="shrink-0 rounded-lg bg-amber-800 text-white px-3 py-1.5 font-medium"
            >
              חזרה לחולון
            </button>
          </div>
        ) : (
          <details className="mt-3 text-xs text-slate-600">
            <summary className="cursor-pointer font-medium text-slate-700 select-none">
              הצגת רשימת {nearbyStores.length} הסניפים שבטווח ({radiusKm} ק"מ)
            </summary>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {nearbyStores.map((st) => (
                <span key={st.store_id} className="bg-slate-100 px-2.5 py-1 rounded-lg">
                  {formatChainAndFormat(st.chain_name_he, st.sub_chain_name)} — {st.name}
                  {st.address_raw && st.address_raw !== "unknown" ? ` (${st.address_raw})` : ""} ·{" "}
                  {st.distance_km !== null
                    ? st.match_quality === "needs_manual_check"
                      ? `~${st.distance_km} ק"מ (משוער)`
                      : `${st.distance_km} ק"מ`
                    : ""}
                </span>
              ))}
            </div>
          </details>
        )}
      </header>

      <section className="bg-white rounded-2xl shadow-sm border border-slate-200 p-4 mb-4">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void runSearch(query);
          }}
          className="flex gap-2"
        >
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="חיפוש מוצר או ברקוד (למשל: חלב, קוטג׳, אורז)..."
            aria-label="חיפוש מוצר"
            className="flex-1 min-h-11 rounded-xl border border-slate-300 px-3.5 py-2 text-base focus:outline-none focus:ring-2 focus:ring-blue-600"
          />
          <button
            type="submit"
            className="min-h-11 rounded-xl bg-blue-600 hover:bg-blue-700 text-white font-semibold px-5 py-2 transition"
          >
            חיפוש
          </button>
        </form>

        <div className="flex flex-wrap gap-2 mt-3">
          {["חלב", "קוטג'", "גבינה לבנה", "ביצים", "אורז", "שמן זית"].map((preset) => (
            <button
              key={preset}
              type="button"
              onClick={() => {
                setQuery(preset);
                void runSearch(preset);
              }}
              className="text-xs bg-slate-100 hover:bg-slate-200 text-slate-800 px-3 py-1.5 rounded-full transition"
            >
              {preset}
            </button>
          ))}
        </div>
        <p className="mt-2.5 text-xs text-slate-500">
          שימו לב: גרסה זו (v1) תומכת במוצרים ארוזים בעלי ברקוד בלבד — פירות, ירקות ובשר טרי הנמכרים במשקל בתפזורת אינם נתמכים כעת, והחיפושים המהירים (וכן סל הדוגמה העתידי) כוללים מוצרים ארוזים בלבד.
        </p>
      </section>

      <main className="flex-1 space-y-3">
        {loading && <p className="text-center text-sm text-slate-600 py-6">טוען מחירים...</p>}
        {errorMsg && (
          <div className="rounded-xl bg-red-50 border border-red-200 p-4 text-sm text-red-800">{errorMsg}</div>
        )}

        {!loading && !errorMsg && products.length === 0 && (
          <p className="text-center text-sm text-slate-500 py-8">לא נמצאו מוצרים תואמים לחיפוש.</p>
        )}

        {products.map((prod) => {
          const sizeText = formatUnitLabel(prod.normalized_amount, prod.normalized_unit, prod.pack_count);
          const hasAnyUnitPrice = prod.store_prices.some(
            (sp) => sp.price_per_100 !== null || sp.price_per_unit !== null
          );
          const hideUnitPrice = Boolean(prod.size_conflict) || (Boolean(prod.price_ratio_suspect) && !hasAnyUnitPrice);
          return (
            <article key={prod.barcode} className="bg-white rounded-2xl shadow-sm border border-slate-200 p-4">
              <div className="flex items-center gap-4 mb-3">
                <ProductThumbnail
                  barcode={prod.barcode}
                  hasLocalImage={Boolean(prod.has_local_image)}
                  displayName={prod.display_name}
                  categorySlug={prod.category_slug}
                  onZoom={(src, title, barcode) => setZoomImage({ src, title, barcode })}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-bold text-lg text-slate-900 leading-snug">{prod.display_name}</h2>
                    {prod.size_conflict && (
                      <span
                        title="הרשתות מפרסמות גודל אריזה שונה לברקוד זה, ולכן מחיר ליחידת מידה הוסתר"
                        className="text-[11px] bg-amber-100 text-amber-900 border border-amber-300 px-2 py-0.5 rounded-full font-medium"
                      >
                        סתירת תכולה בין רשתות
                      </span>
                    )}
                    {prod.price_ratio_suspect && (
                      <span
                        title={
                          hideUnitPrice
                            ? "פער מחיר חריג (מעל פי 2.5) וחשד להתנגשות ברקוד/יחידת מכירה בין הרשתות — מחיר ליחידת מידה הוסתר"
                            : "פער מחיר גבוה (מעל פי 2.5) בין הרשתות למוצר זה"
                        }
                        className="text-[11px] bg-rose-100 text-rose-900 border border-rose-300 px-2 py-0.5 rounded-full font-medium"
                      >
                        פער מחיר חריג בין רשתות
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-slate-500 mt-0.5">
                    ברקוד: <span className="font-mono">{prod.barcode}</span>
                    {prod.manufacturer ? ` · יצרן: ${prod.manufacturer}` : ""}
                    {sizeText && !hideUnitPrice ? ` · תכולה: ${sizeText}` : ""}
                  </p>
                </div>
              </div>

              {prod.store_prices.length === 0 ? (
                <p className="text-xs text-slate-500">אין מחיר זמין בסניפים שבטווח הרדיוס שנבחר.</p>
              ) : (
                <div className="divide-y divide-slate-100 border-t border-slate-100 pt-2">
                  {prod.store_prices.map((sp) => {
                    const promoItems = buildPromoList(sp);
                    const promoKey = `${prod.barcode}:${sp.store_id}`;
                    const promoPopoverId = `promo-pop-${prod.barcode}-${sp.store_id}`;
                    const isPinned = pinnedPromoKey === promoKey;
                    const isHovered = hoveredPromoKey === promoKey;
                    const isPromoOpen = isPinned || isHovered;
                    const hasGeneralPromo = sp.has_promo;

                    const badgeColorClasses = hasGeneralPromo
                      ? isPinned
                        ? "bg-emerald-600 text-white border-emerald-700 ring-2 ring-emerald-200"
                        : "bg-emerald-50 text-emerald-700 border-emerald-400 hover:bg-emerald-100"
                      : isPinned
                        ? "bg-purple-600 text-white border-purple-700 ring-2 ring-purple-200"
                        : "bg-purple-50 text-purple-700 border-purple-400 hover:bg-purple-100";

                    return (
                      <div key={sp.store_id} className="py-2 flex items-center justify-between gap-2 text-sm">
                        <div className="min-w-0">
                          <div className="font-medium text-slate-800 flex flex-wrap items-center gap-1.5">
                            <span>
                              {formatChainAndFormat(sp.chain_name_he, sp.sub_chain_name)} — {sp.store_name}
                              {sp.address_raw && sp.address_raw !== "unknown" ? ` (${sp.address_raw})` : ""}
                            </span>

                            {promoItems.length > 0 && (
                              <span className="relative inline-flex items-center">
                                <button
                                  type="button"
                                  aria-label={`הצגת מבצעים בסניף (${promoItems.length})`}
                                  aria-expanded={isPromoOpen}
                                  aria-describedby={isPromoOpen ? promoPopoverId : undefined}
                                  aria-controls={isPromoOpen ? promoPopoverId : undefined}
                                  onMouseEnter={() => setHoveredPromoKey(promoKey)}
                                  onMouseLeave={() =>
                                    setHoveredPromoKey((prev) => (prev === promoKey ? null : prev))
                                  }
                                  onFocus={() => setHoveredPromoKey(promoKey)}
                                  onBlur={() =>
                                    setHoveredPromoKey((prev) => (prev === promoKey ? null : prev))
                                  }
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setPinnedPromoKey((prev) => (prev === promoKey ? null : promoKey));
                                  }}
                                  className={`w-5 h-5 rounded-full border inline-flex items-center justify-center text-xs font-extrabold leading-none transition cursor-pointer select-none ${badgeColorClasses}`}
                                >
                                  !
                                </button>

                                {isPromoOpen && (
                                  <div
                                    id={promoPopoverId}
                                    role={isPinned ? "dialog" : "tooltip"}
                                    aria-label={`מבצעים בסניף ${sp.store_name}`}
                                    onClick={(e) => e.stopPropagation()}
                                    className={`absolute z-30 bottom-full mb-2 right-0 w-64 sm:w-72 rounded-xl bg-slate-900 text-white p-3 shadow-xl border border-slate-700 text-xs leading-relaxed ${
                                      isPinned ? "pointer-events-auto" : "pointer-events-none"
                                    }`}
                                  >
                                    <div className="flex items-center justify-between gap-2 pb-1.5 mb-1.5 border-b border-slate-700">
                                      <span className="font-bold text-slate-100">
                                        מבצעים בסניף ({promoItems.length})
                                      </span>
                                      {isPinned && (
                                        <button
                                          type="button"
                                          onClick={(e) => {
                                            e.stopPropagation();
                                            setPinnedPromoKey(null);
                                          }}
                                          className="text-slate-400 hover:text-white px-1 text-xs"
                                          aria-label="סגירת חלונית מבצעים"
                                        >
                                          ✕
                                        </button>
                                      )}
                                    </div>
                                    <ul className="space-y-1.5">
                                      {promoItems.map((pm) => (
                                        <li key={pm.promo_id} className="flex items-start gap-1.5">
                                          <span
                                            className={`shrink-0 mt-0.5 px-1.5 py-0.2 rounded text-[10px] font-semibold ${
                                              pm.is_club_only
                                                ? "bg-purple-500/30 text-purple-200 border border-purple-400/40"
                                                : "bg-emerald-500/30 text-emerald-200 border border-emerald-400/40"
                                            }`}
                                          >
                                            {pm.is_club_only ? "מועדון" : "בסניף"}
                                          </span>
                                          <span className="text-slate-100 break-words">{pm.description}</span>
                                        </li>
                                      ))}
                                    </ul>
                                  </div>
                                )}
                              </span>
                            )}
                          </div>

                          <div className="flex flex-wrap items-center gap-1.5 mt-0.5 text-xs text-slate-500">
                            {sp.distance_km !== null && (
                              <span>
                                {sp.match_quality === "needs_manual_check"
                                  ? `~${sp.distance_km} ק"מ (מיקום משוער)`
                                  : `${sp.distance_km} ק"מ (קו אווירי)`}
                              </span>
                            )}
                            {sp.stale && (
                              <span className="bg-amber-100 text-amber-800 px-2 py-0.5 rounded font-medium">
                                נתון ישן
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="text-left shrink-0">
                          <div className="text-base font-bold text-slate-900">₪{Number(sp.price).toFixed(2)}</div>
                          {sp.price_per_100 && prod.normalized_unit && !hideUnitPrice && (
                            <div className="text-xs text-slate-500">
                              ₪{Number(sp.price_per_100).toFixed(2)} ל-100{" "}
                              {prod.normalized_unit === "g" ? "גרם" : 'מ"ל'}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </article>
          );
        })}
      </main>

      {zoomImage && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={zoomImage.title}
          onClick={() => setZoomImage(null)}
          className="fixed inset-0 z-50 bg-slate-900/70 backdrop-blur-sm flex items-center justify-center p-4"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="bg-white rounded-3xl shadow-2xl border border-slate-200 max-w-md w-full p-5 text-center"
          >
            <div className="flex items-center justify-between gap-2 mb-3">
              <div className="text-right min-w-0">
                <h3 className="font-bold text-base text-slate-900 truncate">{zoomImage.title}</h3>
                <p className="text-xs text-slate-500 font-mono">{zoomImage.barcode}</p>
              </div>
              <button
                type="button"
                onClick={() => setZoomImage(null)}
                aria-label="סגירת תמונה מוגדלת"
                className="w-8 h-8 rounded-full bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold text-sm shrink-0"
              >
                ✕
              </button>
            </div>
            <div className="w-72 h-72 sm:w-80 sm:h-80 mx-auto bg-white rounded-2xl border border-slate-100 p-3 flex items-center justify-center">
              <img
                src={zoomImage.src}
                alt={zoomImage.title}
                className="w-full h-full object-contain"
              />
            </div>
          </div>
        </div>
      )}

      <footer className="mt-8 pt-4 border-t border-slate-200 text-xs text-slate-500 space-y-1">
        <p>
          הנתונים מתפרסמים על ידי רשתות השיווק בהתאם לתקנות קידום התחרות בענף המזון (שקיפות מחירים).
        </p>
        <p>
          המחירים המוצגים משקפים מחירי מדף בסניף (לא משלוחים), מבצעי מועדון/אשראי מוחרגים מחישוב המחיר, אין התחייבות למלאי בפועל בסניף, והמרחקים מחושבים בקו אווירי.
        </p>
        <p>
          תמונות המוצרים והסימנים המסחריים שייכים לבעליהם החוקיים (שליפת תמונות כבויה כברירת מחדל). לבקשת הסרה ניתן לפתוח פניה במאגר הפרויקט:{" "}
          <a
            href="https://github.com/smoFF1/supermarket-compare/issues"
            target="_blank"
            rel="noreferrer"
            className="underline hover:text-slate-700"
          >
            GitHub Issues
          </a>
          .
        </p>
      </footer>
    </div>
  );
}
