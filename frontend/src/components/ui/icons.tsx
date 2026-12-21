import { HugeiconsIcon, type IconSvgElement } from "@hugeicons/react";
import activity01 from "@hugeicons/core-free-icons/Activity01Icon";
import aiNetwork from "@hugeicons/core-free-icons/AiNetworkIcon";
import alert02 from "@hugeicons/core-free-icons/Alert02Icon";
import arrowDataTransferHorizontal from "@hugeicons/core-free-icons/ArrowDataTransferHorizontalIcon";
import arrowDown01 from "@hugeicons/core-free-icons/ArrowDown01Icon";
import arrowDown02 from "@hugeicons/core-free-icons/ArrowDown02Icon";
import arrowRight01 from "@hugeicons/core-free-icons/ArrowRight01Icon";
import arrowRight02 from "@hugeicons/core-free-icons/ArrowRight02Icon";
import arrowTurnBackward from "@hugeicons/core-free-icons/ArrowTurnBackwardIcon";
import arrowUp01 from "@hugeicons/core-free-icons/ArrowUp01Icon";
import arrowUp02 from "@hugeicons/core-free-icons/ArrowUp02Icon";
import arrowUpRight01 from "@hugeicons/core-free-icons/ArrowUpRight01Icon";
import bookOpen01 from "@hugeicons/core-free-icons/BookOpen01Icon";
import cancel01 from "@hugeicons/core-free-icons/Cancel01Icon";
import chartDown from "@hugeicons/core-free-icons/ChartDownIcon";
import chartLineData01 from "@hugeicons/core-free-icons/ChartLineData01Icon";
import chartUp from "@hugeicons/core-free-icons/ChartUpIcon";
import checkmarkCircle02 from "@hugeicons/core-free-icons/CheckmarkCircle02Icon";
import clock01 from "@hugeicons/core-free-icons/Clock01Icon";
import command from "@hugeicons/core-free-icons/CommandIcon";
import computer from "@hugeicons/core-free-icons/ComputerIcon";
import copy01 from "@hugeicons/core-free-icons/Copy01Icon";
import dashboardSquare01 from "@hugeicons/core-free-icons/DashboardSquare01Icon";
import database01 from "@hugeicons/core-free-icons/Database01Icon";
import delete02 from "@hugeicons/core-free-icons/Delete02Icon";
import download04 from "@hugeicons/core-free-icons/Download04Icon";
import file02 from "@hugeicons/core-free-icons/File02Icon";
import hardDrive from "@hugeicons/core-free-icons/HardDriveIcon";
import helpCircle from "@hugeicons/core-free-icons/HelpCircleIcon";
import inboxDownload from "@hugeicons/core-free-icons/InboxDownloadIcon";
import key01 from "@hugeicons/core-free-icons/Key01Icon";
import layers01 from "@hugeicons/core-free-icons/Layers01Icon";
import logout03 from "@hugeicons/core-free-icons/Logout03Icon";
import moon02 from "@hugeicons/core-free-icons/Moon02Icon";
import moreHorizontal from "@hugeicons/core-free-icons/MoreHorizontalIcon";
import pencilEdit02 from "@hugeicons/core-free-icons/PencilEdit02Icon";
import percent from "@hugeicons/core-free-icons/PercentIcon";
import pieChart from "@hugeicons/core-free-icons/PieChartIcon";
import play from "@hugeicons/core-free-icons/PlayIcon";
import plusSign from "@hugeicons/core-free-icons/PlusSignIcon";
import refresh01 from "@hugeicons/core-free-icons/Refresh01Icon";
import search01 from "@hugeicons/core-free-icons/Search01Icon";
import securityCheck from "@hugeicons/core-free-icons/SecurityCheckIcon";
import settings01 from "@hugeicons/core-free-icons/Settings01Icon";
import sparkles from "@hugeicons/core-free-icons/SparklesIcon";
import squareLock02 from "@hugeicons/core-free-icons/SquareLock02Icon";
import sun03 from "@hugeicons/core-free-icons/Sun03Icon";
import sunMoon from "@hugeicons/core-free-icons/SunMoonIcon";
import taxes from "@hugeicons/core-free-icons/TaxesIcon";
import tick02 from "@hugeicons/core-free-icons/Tick02Icon";
import upload04 from "@hugeicons/core-free-icons/Upload04Icon";
import userMultiple from "@hugeicons/core-free-icons/UserMultipleIcon";
import view from "@hugeicons/core-free-icons/ViewIcon";
import viewOffSlash from "@hugeicons/core-free-icons/ViewOffSlashIcon";
import wallet01 from "@hugeicons/core-free-icons/Wallet01Icon";
import React from "react";

/**
 * Every icon in the app, named for what it means here. Screens import from this file only, so the
 * icon set can change in one place. Icons are imported one by one: the full package is very large.
 */

export type IconProps = Omit<React.SVGProps<SVGSVGElement>, "ref" | "strokeWidth">;
export type IconComponent = React.FC<IconProps>;

/** Decorative by default; the control around it carries the accessible name. */
const createIcon = (icon: IconSvgElement): IconComponent => {
  const Icon: IconComponent = (props) => (
    <HugeiconsIcon icon={icon} strokeWidth={1.75} aria-hidden="true" {...props} />
  );
  return Icon;
};

export const ActivityIcon = createIcon(activity01);
export const AlertIcon = createIcon(alert02);
export const ArrowDownIcon = createIcon(arrowDown02);
export const ArrowRightIcon = createIcon(arrowRight02);
export const ArrowUpIcon = createIcon(arrowUp02);
export const ArrowUpRightIcon = createIcon(arrowUpRight01);
export const BookIcon = createIcon(bookOpen01);
export const CheckCircleIcon = createIcon(checkmarkCircle02);
export const CheckIcon = createIcon(tick02);
export const ChevronDownIcon = createIcon(arrowDown01);
export const ChevronRightIcon = createIcon(arrowRight01);
export const ChevronUpIcon = createIcon(arrowUp01);
export const ClockIcon = createIcon(clock01);
export const CloseIcon = createIcon(cancel01);
export const CopyIcon = createIcon(copy01);
export const DashboardIcon = createIcon(dashboardSquare01);
export const DatabaseIcon = createIcon(database01);
export const DownloadIcon = createIcon(download04);
export const EditIcon = createIcon(pencilEdit02);
export const EyeIcon = createIcon(view);
export const EyeOffIcon = createIcon(viewOffSlash);
export const FileIcon = createIcon(file02);
export const HardDriveIcon = createIcon(hardDrive);
export const HelpIcon = createIcon(helpCircle);
export const InboxIcon = createIcon(inboxDownload);
export const KeyIcon = createIcon(key01);
export const LayersIcon = createIcon(layers01);
export const LineChartIcon = createIcon(chartLineData01);
export const LockIcon = createIcon(squareLock02);
export const LogOutIcon = createIcon(logout03);
export const MonitorIcon = createIcon(computer);
export const MoonIcon = createIcon(moon02);
export const MoreIcon = createIcon(moreHorizontal);
export const NetworkIcon = createIcon(aiNetwork);
export const PercentIcon = createIcon(percent);
export const PieChartIcon = createIcon(pieChart);
export const PlayIcon = createIcon(play);
export const PlusIcon = createIcon(plusSign);
export const RefreshIcon = createIcon(refresh01);
export const SearchIcon = createIcon(search01);
export const ShortcutsIcon = createIcon(command);
export const SettingsIcon = createIcon(settings01);
export const ShieldCheckIcon = createIcon(securityCheck);
export const SparklesIcon = createIcon(sparkles);
export const SunIcon = createIcon(sun03);
export const TaxIcon = createIcon(taxes);
export const ThemeSwitchIcon = createIcon(sunMoon);
export const TransferIcon = createIcon(arrowDataTransferHorizontal);
export const TrashIcon = createIcon(delete02);
export const TrendingDownIcon = createIcon(chartDown);
export const TrendingUpIcon = createIcon(chartUp);
export const UndoIcon = createIcon(arrowTurnBackward);
export const UploadIcon = createIcon(upload04);
export const UsersIcon = createIcon(userMultiple);
export const WalletIcon = createIcon(wallet01);
