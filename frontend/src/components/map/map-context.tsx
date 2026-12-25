"use client";

import { createContext, useContext } from "react";

import type { WorkloadCoverage } from "@/lib/api";

export type MapSelection = {
  selectedId: string | null;
  select: (id: string | null) => void;
  /** The Network layer, by object id. Null while the layer is off. */
  coverage: Map<string, WorkloadCoverage> | null;
};

export const MapContext = createContext<MapSelection>({ selectedId: null, select: () => {}, coverage: null });

export const useMapSelection = () => useContext(MapContext);
