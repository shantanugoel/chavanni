import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

/** Picks an option in one of our dropdowns by its visible text, as a person does. */
export async function pickOption(dropdown: HTMLElement, option: string | RegExp) {
  if (dropdown instanceof HTMLSelectElement) {
    await userEvent.selectOptions(dropdown, within(dropdown).getByRole("option", { name: option }));
    return;
  }
  await userEvent.click(dropdown);
  await userEvent.click(await screen.findByRole("option", { name: option }));
}
