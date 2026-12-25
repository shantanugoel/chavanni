import { Tooltip } from "@base-ui/react/tooltip";

export interface QuickTipContent {
  /** Printed in bold above the text. */
  label?: string;
  text: string;
}

/** Icons and short amounts all open the same tooltip, so a long ledger has one popup and not hundreds. */
export const quickTip = Tooltip.createHandle<QuickTipContent>();
