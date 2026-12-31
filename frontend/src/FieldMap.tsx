import { useEffect, useRef } from "react";
import { Map as MapLibreMap } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import MapboxDraw from "@mapbox/mapbox-gl-draw";
import "@mapbox/mapbox-gl-draw/dist/mapbox-gl-draw.css";

type Imagery = {
  url: string;
  bounds: [number, number, number, number];
  opacity?: number;
  label?: string;
};

type Props = {
  height?: string;
  geometry?: any | null;
  draw?: boolean;
  center?: [number, number];
  onDraw?: (geometry: any) => void;
  imagery?: Imagery | null;
};

function coordinatesOf(geometry: any): number[][] {
  if (!geometry) return [];
  const out: number[][] = [];
  const walk = (c: any) => {
    if (!c) return;
    if (Array.isArray(c[0])) {
      if (typeof c[0] === "number") out.push(c);
      else c.forEach(walk);
    }
  };
  walk(geometry.coordinates);
  return out;
}

export default function FieldMap({
  height = "420px",
  geometry = null,
  draw = false,
  center = [18.4, 43.5],
  onDraw,
  imagery = null,
}: Props) {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const drawRef = useRef<any>(null);
  const onDrawRef = useRef(onDraw);
  onDrawRef.current = onDraw;

  useEffect(() => {
    if (!containerRef.current) return;
    const map = new MapLibreMap({
      container: containerRef.current,
      style: "https://basemaps.cartocdn.com/gl/positron-gl-style/style.json",
      center,
      zoom: 13,
    });
    mapRef.current = map;
    map.on("error", (e: any) => {
      console.warn("MapLibre error:", e?.error?.message ?? e);
    });
    map.on("load", () => {
      if (geometry) {
        map.addSource("agrova-field", {
          type: "geojson",
          data: { type: "Feature", properties: {}, geometry },
        });
        map.addLayer({
          id: "agrova-field-fill",
          type: "fill",
          source: "agrova-field",
          paint: { "fill-color": "#2f6b4f", "fill-opacity": 0.35 },
        });
        map.addLayer({
          id: "agrova-field-outline",
          type: "line",
          source: "agrova-field",
          paint: { "line-color": "#1f4a36", "line-width": 3 },
        });
        const pts = coordinatesOf(geometry);
        if (pts.length) {
          const lons = pts.map((p) => p[0]);
          const lats = pts.map((p) => p[1]);
          map.fitBounds(
            [[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]],
            { padding: 40, duration: 0 },
          );
        }
      }
      if (draw) {
        const d = new MapboxDraw({
          displayStyles: false,
          styles: [
            {
              id: "draw-polygon-fill",
              type: "polygon",
              filter: ["all", ["==", "$type", "Polygon"]],
              paint: { "fill-color": "#2f6b4f", "fill-opacity": 0.25 },
            },
            {
              id: "draw-polygon-stroke",
              type: "line",
              filter: ["all", ["==", "$type", "Polygon"]],
              layout: { "line-join": "round", "line-cap": "round" },
              paint: { "line-color": "#1f4a36", "line-width": 3 },
            },
          ],
        });
        map.addControl(d, "top-right");
        drawRef.current = d;
        d.on("draw.custom", (e: any) => {
          const feature = e.features?.[0];
          if (feature) onDrawRef.current?.(feature.geometry);
        });
      }
    });
    return () => {
      const d = drawRef.current;
      if (d && typeof d.remove === "function") d.remove();
      drawRef.current = null;
      map.remove();
      mapRef.current = null;
    };
    // Initialise once; geometry updates are handled below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !geometry) return;
    const source = map.getSource("agrova-field") as any;
    if (source) {
      source.setData({ type: "Feature", properties: {}, geometry });
      return;
    }
    if (!map.isStyleLoaded()) {
      map.once("load", () => {
        const src = map.getSource("agrova-field") as any;
        if (src) src.setData({ type: "Feature", properties: {}, geometry });
      });
    }
  }, [geometry]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const apply = () => {
      const oldLayer = map.getLayer("agrova-image");
      if (oldLayer) map.removeLayer("agrova-image");
      const oldSource = map.getSource("agrova-image");
      if (oldSource) map.removeSource("agrova-image");
      if (!imagery) return;
      (map.addSource as any)("agrova-image", {
        type: "image",
        url: imagery.url,
        bounds: imagery.bounds,
      });
      (map.addLayer as any)({
        id: "agrova-image",
        type: "image",
        source: "agrova-image",
        paint: { "raster-opacity": imagery.opacity ?? 0.78 },
      });
    };
    if (map.isStyleLoaded()) apply();
    else map.once("load", apply);
    return () => {
      const map2 = mapRef.current;
      if (!map2) return;
      const oldLayer = map2.getLayer("agrova-image");
      if (oldLayer) map2.removeLayer("agrova-image");
      const oldSource = map2.getSource("agrova-image");
      if (oldSource) map2.removeSource("agrova-image");
    };
  }, [imagery]);

  return <div ref={containerRef} style={{ height, width: "100%", borderRadius: 14, background: "#e8e2d6" }} />;
}