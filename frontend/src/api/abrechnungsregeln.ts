import { useQuery } from "@tanstack/react-query";
import api from "./client";

/** Aktive (vorläufige) Abrechnungsregeln — dieselben Werte, mit denen das
 * Backend rechnet (``backend/app/services/abrechnungsregeln.py``).
 * Erklärtexte und Tooltips nennen Zahlen nur noch von hier. */
export interface Abrechnungsregeln {
  oeffnungsabzug_wand_ab_m2: number;
  hoehenzuschlag_stufe1_ab_m: number;
  hoehenzuschlag_stufe1_faktor: number;
  hoehenzuschlag_stufe2_ueber_m: number;
  hoehenzuschlag_stufe2_faktor: number;
  treppenhaus_faktor: number;
  standard_raumhoehe_m: number;
  vorlaeufig: boolean;
}

export const fetchAbrechnungsregeln = async (): Promise<Abrechnungsregeln> => {
  const { data } = await api.get("/abrechnungsregeln");
  return data;
};

/** Ändert sich nur mit einem Deploy → einmal laden genügt. */
export function useAbrechnungsregeln() {
  return useQuery({
    queryKey: ["abrechnungsregeln"],
    queryFn: fetchAbrechnungsregeln,
    staleTime: Infinity,
  });
}

const de = (n: number, digits: number) => n.toFixed(digits).replace(".", ",");

/** 2.5 → "2,5 m²" */
export const fmtFlaeche = (n: number) => `${n.toLocaleString("de-AT")} m²`;
/** 3 → "3,00 m" */
export const fmtMeter = (n: number) => `${de(n, 2)} m`;
/** 1.12 → "1,12 ×"; 1.5 → "1,5 ×" */
export const fmtFaktor = (n: number) => `${n.toLocaleString("de-AT")} ×`;
