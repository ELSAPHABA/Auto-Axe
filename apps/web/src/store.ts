import { create } from "zustand";

export type RatioKind =
  "global_accounts" | "top_accounts" | "top_positions" | "taker_volume";

type UiState = {
  showRatios: boolean;
  ratioKind: RatioKind;
  favoriteIndicatorIds: string[];
  toggleFavoriteIndicator: (id: string) => void;
  toggleRatios: () => void;
  setRatioKind: (kind: RatioKind) => void;
};

export const useUi = create<UiState>((set) => ({
  showRatios: false,
  ratioKind: "global_accounts",
  favoriteIndicatorIds: [],
  // Definition IDs only, in memory for this tab; never an access grant.
  toggleFavoriteIndicator: (id) =>
    set((old) => ({
      favoriteIndicatorIds: old.favoriteIndicatorIds.includes(id)
        ? old.favoriteIndicatorIds.filter((item) => item !== id)
        : [...old.favoriteIndicatorIds, id],
    })),
  toggleRatios: () => set((old) => ({ showRatios: !old.showRatios })),
  setRatioKind: (kind) => set({ ratioKind: kind }),
}));
