import React, { useEffect, useState } from "react";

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
  distance_km: number | null;
  last_synced_at: string | null;
  stale: boolean;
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
  distance_km: number | null;
  price: string;
  price_per_100: string | null;
  price_per_unit: string | null;
  has_promo: boolean;
  has_club_promo: boolean;
  promo_description: string | null;
  stale: boolean;
}

interface ProductItem {
  barcode: string;
  display_name: string;
  manufacturer: string | null;
  normalized_amount: string | null;
  normalized_unit: string | null;
  pack_count: number;
  store_prices: StorePriceOffer[];
}

interface ChainFreshness {
  chain_id: string;
  name_he: string;
  threshold_hours: number;
  last_successful_run: string | null;
  tracked_stores_count: number;
  fresh_stores_count: number;
  is_stale: boolean;
}

interface FreshnessInfo {
  total_tracked_stores: number;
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

  useEffect(() => {
    fetch("/api/v1/cities")
      .then((r) => r.json())
      .then((data: CityCentroid[]) => {
        setCities(data);
        const holon = data.find((c) => c.city_he === "חולון");
        if (holon) setCoords({ lat: holon.lat, lng: holon.lng });
      })
      .catch(() => {});

    fetch("/api/v1/system/freshness")
      .then((r) => r.json())
      .then((data: FreshnessInfo) => setFreshness(data))
      .catch(() => {});
  }, []);

  useEffect(() => {
    fetch(`/api/v1/stores/nearby?lat=${coords.lat}&lng=${coords.lng}&radius_km=${radiusKm}`)
      .then((r) => r.json())
      .then((data: NearbyStore[]) => setNearbyStores(data))
      .catch(() => setNearbyStores([]));
  }, [coords, radiusKm]);

  const runSearch = async (searchQuery: string) => {
    const trimmed = searchQuery.trim();
    if (!trimmed) {
      setProducts([]);
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const params = new URLSearchParams({
        q: trimmed,
        limit: "30",
        lat: String(coords.lat),
        lng: String(coords.lng),
        radius_km: String(radiusKm),
      });
      const res = await fetch(`/api/v1/products/search?${params.toString()}`);
      if (!res.ok) throw new Error(`שגיאת שרת (${res.status})`);
      const data = await res.json();
      setProducts(data.products || []);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "שגיאה בחיפוש מוצרים");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    runSearch(query);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [coords, radiusKm]);

  const handleCityChange = (cityName: string) => {
    setSelectedCity(cityName);
    const found = cities.find((c) => c.city_he === cityName);
    if (found) setCoords({ lat: found.lat, lng: found.lng });
  };

  const handleUseBrowserGeo = () => {
    if (!navigator.geolocation) return;
    navigator.geolocation.getCurrentPosition((pos) => {
      setSelectedCity("המיקום שלי");
      setCoords({ lat: pos.coords.latitude, lng: pos.coords.longitude });
    });
  };

  const staleChains = freshness?.chains.filter((c) => c.is_stale) ?? [];
  const sortedSyncs = (freshness?.chains ?? [])
    .map((c) => c.last_successful_run)
    .filter((v): v is string => Boolean(v))
    .sort();
  const latestSync = sortedSyncs.length > 0 ? sortedSyncs[sortedSyncs.length - 1] : null;

  return (
    <div className="min-h-screen flex flex-col max-w-3xl mx-auto px-4 py-5">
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
            {freshness.chains.map((ch) => (
              <span
                key={ch.chain_id}
                className={
                  ch.is_stale
                    ? "bg-amber-100 text-amber-900 border border-amber-300 px-2.5 py-0.5 rounded-full"
                    : "bg-slate-100 text-slate-700 border border-slate-200 px-2.5 py-0.5 rounded-full"
                }
              >
                {ch.name_he}: {ch.fresh_stores_count}/{ch.tracked_stores_count} סניפים ·{" "}
                {formatRelativeTime(ch.last_successful_run)}
              </span>
            ))}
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

        {nearbyStores.length === 0 ? (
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
                  {st.distance_km} ק"מ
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
            runSearch(query);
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
                runSearch(preset);
              }}
              className="text-xs bg-slate-100 hover:bg-slate-200 text-slate-800 px-3 py-1.5 rounded-full transition"
            >
              {preset}
            </button>
          ))}
        </div>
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
          return (
            <article key={prod.barcode} className="bg-white rounded-2xl shadow-sm border border-slate-200 p-4">
              <div className="flex items-start justify-between gap-2 mb-2">
                <div>
                  <h2 className="font-bold text-base text-slate-900">{prod.display_name}</h2>
                  <p className="text-xs text-slate-500">
                    ברקוד: <span className="font-mono">{prod.barcode}</span>
                    {prod.manufacturer ? ` · יצרן: ${prod.manufacturer}` : ""}
                    {sizeText ? ` · תכולה: ${sizeText}` : ""}
                  </p>
                </div>
              </div>

              {prod.store_prices.length === 0 ? (
                <p className="text-xs text-slate-500">אין מחיר זמין בסניפים שבטווח הרדיוס שנבחר.</p>
              ) : (
                <div className="divide-y divide-slate-100 border-t border-slate-100 pt-2">
                  {prod.store_prices.map((sp) => (
                    <div key={sp.store_id} className="py-2 flex items-center justify-between gap-2 text-sm">
                      <div>
                        <div className="font-medium text-slate-800">
                          {formatChainAndFormat(sp.chain_name_he, sp.sub_chain_name)} — {sp.store_name}
                          {sp.address_raw && sp.address_raw !== "unknown" ? ` (${sp.address_raw})` : ""}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 mt-0.5 text-xs text-slate-500">
                          {sp.distance_km !== null && <span>{sp.distance_km} ק"מ (קו אווירי)</span>}
                          {sp.has_promo && (
                            <span
                              title={sp.promo_description ?? undefined}
                              className="bg-emerald-100 text-emerald-800 px-2 py-0.5 rounded font-medium"
                            >
                              יש מבצע בסניף{sp.promo_description ? `: ${sp.promo_description}` : ""}
                            </span>
                          )}
                          {sp.has_club_promo && (
                            <span className="bg-purple-100 text-purple-800 px-2 py-0.5 rounded font-medium">
                              מבצע מועדון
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
                        {sp.price_per_100 && prod.normalized_unit && (
                          <div className="text-xs text-slate-500">
                            ₪{Number(sp.price_per_100).toFixed(2)} ל-100 {prod.normalized_unit === "g" ? "גרם" : 'מ"ל'}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </article>
          );
        })}
      </main>

      <footer className="mt-8 pt-4 border-t border-slate-200 text-xs text-slate-500 space-y-1">
        <p>
          הנתונים מתפרסמים על ידי רשתות השיווק בהתאם לתקנות קידום התחרות בענף המזון (שקיפות מחירים).
        </p>
        <p>
          המחירים המוצגים משקפים מחירי מדף בסניף (לא משלוחים), מבצעי מועדון/אשראי מוחרגים מחישוב המחיר, אין התחייבות למלאי בפועל בסניף, והמרחקים מחושבים בקו אווירי.
        </p>
      </footer>
    </div>
  );
}
