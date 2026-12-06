import { describe, expect, it, vi } from "vitest";

import { createStructureHoverTracker, type StructureHoverEvent } from "@/utils/structureHover";

function setup() {
  const actions = {
    highlight: vi.fn(),
    downplay: vi.fn(),
    isOnBar: vi.fn((_x: number, _y: number): boolean => false),
    refreshTooltip: vi.fn(),
  };
  const tracker = createStructureHoverTracker(actions);
  // 指针没有落在柱段上时，ECharts 不给下标
  const on = (seriesIndex?: number, dataIndex?: number): StructureHoverEvent => ({
    seriesIndex,
    dataIndex,
    event: { offsetX: 310, offsetY: 140 },
  });
  return { actions, tracker, on };
}

// 指针离开柱段后又没有落到别的柱段上时，清空放在微任务里
const afterEvent = () => Promise.resolve();

describe("structure chart hover tracker", () => {
  it("highlights the hovered bar and re-renders the tooltip at the pointer", () => {
    const { actions, tracker, on } = setup();

    tracker.hover(on(2, 3));

    expect(tracker.target).toEqual({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.highlight).toHaveBeenCalledExactlyOnceWith({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.refreshTooltip).toHaveBeenCalledExactlyOnceWith(310, 140);
  });

  it("ignores repeated moves within the same bar and moves that hit no bar", () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();

    tracker.hover(on(2, 3));
    tracker.hover(on());

    expect(tracker.target).toEqual({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.highlight).not.toHaveBeenCalled();
    expect(actions.refreshTooltip).not.toHaveBeenCalled();
  });

  it("keeps the hovered bar as target when the pointer moves on to another bar", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();
    actions.isOnBar.mockReturnValue(true);

    tracker.leave(on(2, 3));
    // ECharts 在 mouseout 之后、mousemove 之前渲染 tooltip，这时读到的仍是刚离开的柱段
    const renderedTarget = tracker.target;
    tracker.hover(on(4, 3));
    await afterEvent();

    expect(renderedTarget).toEqual({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.isOnBar).toHaveBeenCalledExactlyOnceWith(310, 140);
    expect(tracker.target).toEqual({ seriesIndex: 4, dataIndex: 3 });
    expect(actions.downplay).toHaveBeenCalledExactlyOnceWith({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.highlight).toHaveBeenCalledExactlyOnceWith({ seriesIndex: 4, dataIndex: 3 });
    // 只为新的柱段重绘一次，不会再清空目标去渲染另一种高度的列表
    expect(actions.refreshTooltip).toHaveBeenCalledExactlyOnceWith(310, 140);
  });

  it("clears the target without re-rendering when the pointer leaves to blank space", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();

    tracker.leave(on(2, 3));
    tracker.hover(on());
    await afterEvent();

    // 目标在这次事件渲染 tooltip 之前就已清空，「当月各项目」只渲染一次
    expect(tracker.target).toBeNull();
    expect(actions.isOnBar).toHaveBeenCalledExactlyOnceWith(310, 140);
    expect(actions.downplay).toHaveBeenCalledExactlyOnceWith({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.refreshTooltip).not.toHaveBeenCalled();
  });

  it("keeps the bar highlighted when the pointer only moves onto its label", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();
    actions.isOnBar.mockReturnValue(true);

    tracker.leave(on(2, 3));
    tracker.hover(on(2, 3));
    await afterEvent();

    expect(tracker.target).toEqual({ seriesIndex: 2, dataIndex: 3 });
    // 移出时取消过高亮，回到同一根柱段上要恢复
    expect(actions.highlight).toHaveBeenCalledExactlyOnceWith({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.refreshTooltip).not.toHaveBeenCalled();
  });

  it("clears the target when a bar was expected but the mouse reports none", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();
    actions.isOnBar.mockReturnValue(true);

    tracker.leave(on(2, 3));
    tracker.hover(on());
    await afterEvent();

    expect(tracker.target).toBeNull();
    expect(actions.refreshTooltip).toHaveBeenCalledExactlyOnceWith(310, 140);
  });

  it("ignores mouseout from another bar", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();

    tracker.leave(on(1, 3));
    tracker.leave(on(2, 0));
    await afterEvent();

    expect(tracker.target).toEqual({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.isOnBar).not.toHaveBeenCalled();
    expect(actions.downplay).not.toHaveBeenCalled();
  });

  it("drops the highlight when the pointer leaves the chart, and the target when the option is recomputed", async () => {
    const { actions, tracker, on } = setup();
    tracker.hover(on(2, 3));
    vi.clearAllMocks();
    actions.isOnBar.mockReturnValue(true);

    tracker.leave(on(2, 3));
    tracker.leaveChart();
    await afterEvent();

    expect(tracker.target).toBeNull();
    expect(actions.downplay).toHaveBeenCalledWith({ seriesIndex: 2, dataIndex: 3 });
    expect(actions.refreshTooltip).not.toHaveBeenCalled();

    tracker.hover(on(2, 3));
    vi.clearAllMocks();

    tracker.reset();

    expect(tracker.target).toBeNull();
    // 图表重绘时会整体复位高亮
    expect(actions.downplay).not.toHaveBeenCalled();
  });
});
