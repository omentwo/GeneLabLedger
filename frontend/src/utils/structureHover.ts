import type { StructureBarTarget } from "./structureTooltip";

/** 图表在 mousemove / mouseout 里给出的目标与指针位置 */
export type StructureHoverEvent = {
  seriesIndex?: number;
  dataIndex?: number;
  event?: { offsetX?: number; offsetY?: number };
};

type StructureHoverActions = {
  highlight: (target: StructureBarTarget) => void;
  downplay: (target: StructureBarTarget) => void;
  /** 指针位置是否还在柱段上（柱段或柱内的数字） */
  isOnBar: (x: number, y: number) => boolean;
  /** 悬停目标变化后，让 tooltip 按指针位置重新渲染 */
  refreshTooltip: (x: number, y: number) => void;
};

function pointOf(event: StructureHoverEvent): [number, number] | null {
  const { offsetX, offsetY } = event.event ?? {};
  return typeof offsetX === "number" && typeof offsetY === "number" ? [offsetX, offsetY] : null;
}

function barOf(event: StructureHoverEvent): StructureBarTarget | null {
  const { seriesIndex, dataIndex } = event ?? {};
  return typeof seriesIndex === "number" && typeof dataIndex === "number" ? { seriesIndex, dataIndex } : null;
}

function isSameBar(a: StructureBarTarget | null, b: StructureBarTarget | null): boolean {
  return !!a && !!b && a.seriesIndex === b.seriesIndex && a.dataIndex === b.dataIndex;
}

/** mouseout 的目标是否就是当前柱段（指针挪到同一柱段的文字上时下标相同） */
function leaves(event: StructureHoverEvent, target: StructureBarTarget): boolean {
  const bar = barOf(event);
  return !bar || (bar.seriesIndex === target.seriesIndex && bar.dataIndex === target.dataIndex);
}

/**
 * 记录「月度项目构成」当前悬停的柱段，并驱动柱段高亮与 tooltip 重绘。
 *
 * 同一次鼠标事件里 ECharts 先渲染 tooltip、后才派发 mousemove，formatter 读到的是上一次
 * 的目标。tooltip 的定位又按 50ms 节流，一次事件里先后渲染出两种高度的内容时，前一种会被
 * 短暂留在错误的位置，看起来就是 tooltip 先落下去再弹回来。所以指针移出柱段时先判断它
 * 落在哪里：空白处立即清空目标，另一根柱段则保留目标等 mousemove 来换，让每次事件里的
 * tooltip 与最终内容等高。
 */
export function createStructureHoverTracker(actions: StructureHoverActions) {
  let target: StructureBarTarget | null = null;
  // 指针移出后仍在柱段之间，等 mousemove 换成新目标期间保留的旧目标
  let leaving: StructureBarTarget | null = null;

  function refresh(event: StructureHoverEvent): void {
    const point = pointOf(event);
    if (point) actions.refreshTooltip(point[0], point[1]);
  }

  return {
    /** 当前悬停的柱段；不在柱段上时为 null */
    get target(): StructureBarTarget | null {
      return target;
    },
    /** 指针在图表内移动（由 mousemove 驱动） */
    hover(event: StructureHoverEvent): void {
      const next = barOf(event);
      // ECharts 不为空白处派发 mousemove，离开柱段时的清空都由 leave 负责
      if (!next) return;
      const changed = !isSameBar(target, next);
      // 同一根柱段内移动会反复触发，只在目标变化（或移出后又回到同一根）时处理。
      // 目标只会经 leave 更换，旧柱段的 downplay 已在那里做过。
      if (!changed && !leaving) return;
      leaving = null;
      target = next;
      actions.highlight(next);
      // 这次事件里 tooltip 读到的还是旧目标，按指针当前位置让它重绘一次
      if (changed) refresh(event);
    },
    /** 指针移出柱段（由 mouseout 驱动，早于这次事件的 tooltip 渲染） */
    leave(event: StructureHoverEvent): void {
      if (!target || !leaves(event, target)) return;
      // 手动 highlight 会占住该柱段的高亮位，ECharts 自带的「移出取消高亮」因此被跳过，
      // 所以每次 highlight 都要在移出时配对一次 downplay。
      actions.downplay(target);
      const point = pointOf(event);
      // 落在空白处：立即清空，这次事件直接渲染「当月各项目」
      if (!point || !actions.isOnBar(point[0], point[1])) {
        target = null;
        leaving = null;
        return;
      }
      leaving = target;
      queueMicrotask(() => {
        // 同一次事件里已经换好目标
        if (!leaving) return;
        leaving = null;
        target = null;
        refresh(event);
      });
    },
    /** 指针离开图表 */
    leaveChart(): void {
      leaving = null;
      if (target) actions.downplay(target);
      target = null;
    },
    /** option 重算后下标可能失效；图表里的高亮与变淡由图表在重绘时复位 */
    reset(): void {
      target = null;
      leaving = null;
    },
  };
}
