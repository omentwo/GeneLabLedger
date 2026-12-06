import { describe, expect, it } from "vitest";

import {
  buildStructureTooltip,
  type StructureTooltipInput,
  type StructureTooltipSource,
} from "@/utils/structureTooltip";

const months = ["2026-01", "2026-02", "2026-11", "2026-12"];
const sources: StructureTooltipSource[] = [
  { name: "TB", color: "#2e6d9e", totals: new Map([["2026-01", 3], ["2026-12", 1250]]) },
  { name: "EGFR & <L858R>", color: "#1f8080", totals: new Map([["2026-02", 7]]) },
];
const monthParams = [
  { axisValue: "2026-12", seriesIndex: 0, seriesName: "TB", value: 1250, color: "#2e6d9e" },
  { axisValue: "2026-12", seriesIndex: 1, seriesName: "EGFR & <L858R>", value: 0, color: "#1f8080" },
];
const colors = {
  text: "#111111",
  muted: "#666666",
  accent: "#2266cc",
  activeBackground: "rgba(34, 102, 204, 0.12)",
};

// 标签换成空格再交给 DOM 解码实体，得到的文本与页面上看到的一致
function text(html: string): string {
  const container = document.createElement("div");
  container.innerHTML = html.replace(/<[^>]+>/g, " ");
  return (container.textContent ?? "").replace(/\s+/g, " ").trim();
}

function build(overrides: Partial<StructureTooltipInput> = {}): string {
  return buildStructureTooltip({
    params: monthParams,
    target: null,
    sources,
    months,
    colors,
    formatCount: (value) => value.toLocaleString("en-US"),
    ...overrides,
  });
}

describe("structure chart tooltip", () => {
  it("lists every visible month for the hovered project and marks the hovered month", () => {
    const html = build({ target: { seriesIndex: 0, dataIndex: 3 } });
    expect(text(html)).toBe("TB 各月实验例数 2026年1月 3 2026年2月 0 2026年11月 0 2026年12月 · 当前 1,250");
    expect(html).toContain('font-weight:700;">2026年12月 · 当前');
    expect(html).toContain('font-size:14px;font-weight:700;">1,250');
  });

  it("marks the hovered month even when the project has no record that month", () => {
    const html = build({ target: { seriesIndex: 1, dataIndex: 2 } });
    expect(text(html)).toBe("EGFR & <L858R> 各月实验例数 2026年1月 0 2026年2月 7 2026年11月 · 当前 0 2026年12月 0");
  });

  it("falls back to the per-month comparison when no bar is hovered", () => {
    expect(text(build())).toBe("2026-12 TB 1,250 EGFR & <L858R> 0");
  });

  it("falls back when the hovered series is gone or the month index is out of range", () => {
    const expected = text(build());
    expect(text(build({ target: { seriesIndex: 5, dataIndex: 0 } }))).toBe(expected);
    expect(text(build({ target: { seriesIndex: 0, dataIndex: months.length } }))).toBe(expected);
    expect(text(build({ target: { seriesIndex: 0, dataIndex: -1 } }))).toBe(expected);
  });

  it("returns an empty string without formatter params", () => {
    expect(build({ params: undefined })).toBe("");
    expect(build({ params: [] })).toBe("");
    expect(build({ params: "2026-12" })).toBe("");
  });

  it("escapes project names and colors in both layouts", () => {
    const hostile: StructureTooltipSource[] = [
      { name: '<img src=x onerror="alert(1)">', color: 'red;" onmouseover="alert(1)', totals: new Map() },
    ];
    const projectView = build({ sources: hostile, target: { seriesIndex: 0, dataIndex: 0 } });
    expect(projectView).not.toContain("<img");
    expect(projectView).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
    expect(projectView).not.toContain('onmouseover="alert(1)"');

    const fallback = build({
      params: [{ axisValue: '2026-12"><script>', seriesName: "<b>TB</b>", value: 1, color: '#fff"><script>' }],
    });
    expect(fallback).not.toContain("<script>");
    expect(fallback).not.toContain("<b>TB</b>");
    expect(text(fallback)).toBe('2026-12"><script> <b>TB</b> 1');
  });

  it("escapes theme colors even when the project name is plain", () => {
    const html = build({
      colors: { ...colors, accent: '#2266cc" onmouseover="alert(1)' },
      target: { seriesIndex: 0, dataIndex: 3 },
    });
    expect(html).not.toContain('onmouseover="alert(1)"');
  });
});
