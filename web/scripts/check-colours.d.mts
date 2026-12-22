export interface Measured {
  what: string;
  value: number;
  least: number;
}
export function measure(css: string): Measured[];
