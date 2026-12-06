import { escapeHtml } from "@/utils/escapeHtml";

/** 当前悬停的柱段，用 series 与数据项的下标定位。 */
export type StructureBarTarget = { seriesIndex: number; dataIndex: number };

/** 与图表 series 顺序一一对应的数据源；totals 是该项目的「月份 → 例数」。 */
export type StructureTooltipSource = {
  name: string;
  color: string;
  totals: ReadonlyMap<string, number>;
};

type StructureTooltipParam = {
  axisValue?: string;
  seriesName?: string;
  value?: number;
  color?: string;
};

export type StructureTooltipInput = {
  /** ECharts 轴触发的 tooltip 传给 formatter 的参数 */
  params: unknown;
  /** 当前悬停的柱段；不在柱段上时为 null */
  target: StructureBarTarget | null;
  sources: readonly StructureTooltipSource[];
  /** 可见月份，与 x 轴类目一致 */
  months: readonly string[];
  colors: {
    text: string;
    muted: string;
    accent: string;
    activeBackground: string;
  };
  formatCount: (value: number) => string;
};

const DOT_STYLE = "width:8px;height:8px;border-radius:50%;flex:none;";
const LAYOUT_STYLE = "font-size:12px;line-height:1.5;";

function monthLabel(month: string): string {
  return `${month.slice(0, 4)}年${Number(month.slice(5))}月`;
}

/**
 * 「月度项目构成」的 tooltip：悬停在某一段上时列出该项目各月的例数并标出当前月，
 * 否则退回当月各项目的对比。
 */
export function buildStructureTooltip(input: StructureTooltipInput): string {
  const items = (Array.isArray(input.params) ? input.params : []) as StructureTooltipParam[];
  if (!items.length) return "";
  const textColor = escapeHtml(input.colors.text);
  const mutedColor = escapeHtml(input.colors.muted);
  const accentColor = escapeHtml(input.colors.accent);
  const { target, sources, months, formatCount } = input;

  const source = target ? sources[target.seriesIndex] : undefined;
  if (target && source && target.dataIndex >= 0 && target.dataIndex < months.length) {
    const swatchColor = escapeHtml(source.color);
    const title = escapeHtml(source.name);
    const rows = months.map((month, index) => {
      const value = source.totals.get(month) ?? 0;
      const active = index === target.dataIndex;
      const label = escapeHtml(monthLabel(month));
      const rowStyle = [
        "display:flex",
        "align-items:center",
        "gap:8px",
        "min-width:170px",
        "padding:4px 6px",
        "margin:2px -6px",
        "border-radius:6px",
        `opacity:${active ? "1" : "0.82"}`,
        active ? `background:${escapeHtml(input.colors.activeBackground)}` : "",
        active ? `box-shadow:inset 0 0 0 1px ${accentColor}` : "",
      ].filter(Boolean).join(";");
      return `<div style="${rowStyle}">`
        + `<span style="${DOT_STYLE}background:${swatchColor};"></span>`
        + `<span style="flex:1;color:${textColor};font-size:12px;font-weight:${active ? "700" : "400"};">${label}${active ? " · 当前" : ""}</span>`
        + `<span style="color:${active ? accentColor : textColor};font-size:${active ? "14" : "12"}px;font-weight:${active ? "700" : "500"};">${formatCount(value)}</span>`
        + "</div>";
    }).join("");
    return `<div style="${LAYOUT_STYLE}">`
      + `<div style="color:${textColor};font-weight:700;margin-bottom:2px;">${title}</div>`
      + `<div style="color:${mutedColor};margin-bottom:6px;">各月实验例数</div>${rows}</div>`;
  }

  // 未命中具体柱段（例如在某一月的空白处）时，退回「当月各项目」对比。
  const title = escapeHtml(String(items[0]?.axisValue ?? ""));
  const rows = items.map((item) => {
    const swatch = escapeHtml(item.color ?? input.colors.accent);
    const name = escapeHtml(item.seriesName ?? "");
    const value = formatCount(Number(item.value ?? 0));
    return `<div style="display:flex;align-items:center;gap:8px;min-width:150px;padding:4px 6px;margin:2px -6px;">`
      + `<span style="${DOT_STYLE}background:${swatch};"></span>`
      + `<span style="flex:1;color:${textColor};font-size:12px;">${name}</span>`
      + `<span style="color:${textColor};font-size:12px;font-weight:500;">${value}</span>`
      + "</div>";
  }).join("");
  return `<div style="${LAYOUT_STYLE}">`
    + `<div style="color:${mutedColor};margin-bottom:6px;">${title}</div>${rows}</div>`;
}
