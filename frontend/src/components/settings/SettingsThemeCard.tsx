import { Palette } from "../ui/icons";
import { ThemePicker } from "../common/ThemePicker";
import { Card } from "../ui";

/** The same picker as the top bar's Theme button, with room for bigger rows. */
export function SettingsThemeCard() {
  return (
    <Card className="p-5 space-y-3">
      <div>
        <h2 className="text-lg font-semibold flex items-center gap-2">
          <Palette className="w-4 h-4 text-accent" />
          <span>Theme</span>
        </h2>
      </div>
      <ThemePicker columns="wide" />
    </Card>
  );
}
