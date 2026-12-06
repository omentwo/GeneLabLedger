<script setup lang="ts">
import type { EChartsCoreOption } from "echarts/core";
import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import {
  AriaComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

echarts.use([
  AriaComponent,
  BarChart,
  GridComponent,
  LegendComponent,
  LineChart,
  SVGRenderer,
  TooltipComponent,
]);

type ChartHoverPayload = {
  seriesIndex?: number;
  dataIndex?: number;
  seriesName?: string;
  value?: unknown;
  event?: { offsetX?: number; offsetY?: number };
};
type ChartBarTarget = {
  seriesIndex: number;
  dataIndex: number;
};

const props = defineProps<{
  option: EChartsCoreOption;
  label: string;
}>();
const emit = defineEmits<{
  chartClick: [params: unknown];
  chartHover: [params: ChartHoverPayload];
  chartHoverEnd: [params: ChartHoverPayload];
  chartLeave: [];
}>();

const chartElement = ref<HTMLDivElement | null>(null);
let chart: ReturnType<typeof echarts.init> | null = null;
let resizeObserver: ResizeObserver | null = null;
let renderedSize = { width: 0, height: 0 };

function render(): void {
  if (!chart) return;
  // notMerge 重绘会换掉 series model，ECharts 的高亮与变淡记录随之失效。悬停中
  // 重绘后移出图表，柱段会一直停在变淡或高亮态，所以先把上一次的状态复位。
  chart.dispatchAction({ type: "downplay" });
  chart.dispatchAction({ type: "hideTip" });
  chart.setOption(props.option, { notMerge: true });
}

function dispatchBarState(target: ChartBarTarget, type: "highlight" | "downplay"): void {
  chart?.dispatchAction({ type, ...target });
}

// 指针位置是否落在图形元素上。ECharts 先渲染 tooltip、后才派发 mousemove，监听方在指针
// 移出柱段时需要提前知道它是否到了另一根柱段上。这里用的是 zrender 自己的命中测试，
// 与事件判定悬停元素的结果一致；绘图区内能被命中的只有柱段和柱内的文字。
function hasMarkAt(x: number, y: number): boolean {
  return !!chart?.getZr().findHover(x, y)?.target;
}

defineExpose({
  highlight: (target: ChartBarTarget) => dispatchBarState(target, "highlight"),
  downplay: (target: ChartBarTarget) => dispatchBarState(target, "downplay"),
  hasMarkAt,
  // 悬停目标变化后，让 tooltip 按当前指针位置重新渲染
  refreshTooltip: (x: number, y: number) => chart?.dispatchAction({ type: "showTip", x, y }),
});

onMounted(() => {
  if (!chartElement.value) return;
  chart = echarts.init(chartElement.value, undefined, { renderer: "svg" });
  chart.on("click", (params) => emit("chartClick", params));
  // 用 mousemove 而不是 mouseover：轴触发的 tooltip 在 mousemove 阶段渲染，监听方
  // 要在同一次事件里拿到目标；且指针回到同一元素时 zrender 不会再次派发 mouseover。
  chart.on("mousemove", (params) => emit("chartHover", params as ChartHoverPayload));
  chart.on("mouseout", (params) => emit("chartHoverEnd", params as ChartHoverPayload));
  chart.on("globalout", () => emit("chartLeave"));
  render();
  renderedSize = {
    width: chartElement.value.clientWidth,
    height: chartElement.value.clientHeight,
  };
  // ResizeObserver 的首次回调与入场动画同时发生且尺寸未变，
  // 此时 resize 会打断柱子的生长动画，因此只在尺寸真正变化时 resize
  resizeObserver = new ResizeObserver((entries) => {
    const entry = entries[entries.length - 1];
    if (!entry) return;
    const width = Math.round(entry.contentRect.width);
    const height = Math.round(entry.contentRect.height);
    if (width <= 0 || height <= 0) return;
    if (width === renderedSize.width && height === renderedSize.height) return;
    renderedSize = { width, height };
    chart?.resize();
  });
  resizeObserver.observe(chartElement.value);
});

watch(() => props.option, render, { deep: true });

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  chart?.dispose();
  chart = null;
});
</script>

<template>
  <div ref="chartElement" class="dashboard-chart" role="img" :aria-label="label" />
</template>

<style scoped>
.dashboard-chart {
  width: 100%;
  height: 100%;
  min-height: inherit;
}
</style>
