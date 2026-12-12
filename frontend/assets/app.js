const app = document.querySelector("#app");
const themeToggle = document.querySelector(".theme-toggle");

function syncThemeToggle() {
  if (!themeToggle) return;
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  const label = dark ? "切换到浅色模式" : "切换到深色模式";
  themeToggle.setAttribute("aria-pressed", String(dark));
  themeToggle.setAttribute("aria-label", label);
  themeToggle.title = label;
}

if (themeToggle) {
  syncThemeToggle();
  themeToggle.addEventListener("click", () => {
    const dark = document.documentElement.getAttribute("data-theme") !== "dark";
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    try {
      localStorage.setItem("theme", dark ? "dark" : "light");
    } catch (error) {
      /* 隐私模式下 localStorage 可能不可用，忽略 */
    }
    syncThemeToggle();
  });
}

const reportTypes = {
  report: "专题报告",
  consultation: "咨询报告",
  research: "研究论文",
  progress: "进展报告",
  assessment: "评估报告",
  brief: "研究简报",
};
const versions = {
  "original report": "原版",
  "final report": "正式版",
  "updated report": "更新版",
  "revised report": "修订版",
  "consultative report": "征求意见稿",
  "consultation report": "征求意见稿",
  "discussion paper": "讨论稿",
  "interim report": "阶段报告",
  consultation: "征求意见稿",
  revision: "修订版",
};
const pending = {
  pending_summary: "待生成中文摘要",
  summary_retry: "摘要待重试",
  review: "摘要待核对",
  metadata: "暂无可用正文",
};

function element(name, className, ...children) {
  const node = document.createElement(name);
  if (className) node.className = className;
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function link(label, url, className, external = false) {
  const node = element("a", className, label);
  node.href = url;
  if (external) {
    node.target = "_blank";
    node.rel = "noopener noreferrer";
  }
  return node;
}

async function getJSON(path) {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    const error = new Error("请求失败");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function tag(value, className = "tag") {
  return value ? element("span", className, value) : null;
}

function titleOf(item) {
  return item.title_zh || item.title;
}

function detailURL(id, previousSearch = "") {
  const path = "/reports/" + encodeURIComponent(id);
  return previousSearch ? path + "?" + new URLSearchParams({ from: previousSearch }) : path;
}

function scanLabel(health) {
  if (!health) return "暂时无法读取采集状态";
  const failed = (health.sources || []).filter((source) => source.source_error);
  if (failed.length) return failed.length + " 个来源采集失败";
  if (!health.last_successful_scan) return "等待首次采集";
  const value = new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    hour12: false, timeZone: health.timezone || "Asia/Shanghai",
  }).format(new Date(health.last_successful_scan));
  return "最近采集 " + value;
}

function filterForm(params, sources) {
  const form = element("form", "filter surface");
  form.action = "/";
  const input = element("input");
  input.type = "search";
  input.name = "q";
  input.placeholder = "搜索中文或英文标题";
  input.maxLength = 160;
  input.value = params.get("q") || "";
  const select = element("select");
  select.name = "report_type";
  select.add(new Option("全部类型", ""));
  for (const [value, label] of Object.entries(reportTypes)) select.add(new Option(label, value));
  select.value = params.get("report_type") || "";
  const source = element("select");
  source.name = "source_key";
  source.add(new Option("全部机构", ""));
  for (const item of sources) source.add(new Option(item.name, item.key));
  source.value = params.get("source_key") || "";
  const submit = element("button", "action", "搜索");
  submit.type = "submit";
  form.append(
    element("label", "field search", "关键词", input),
    element("label", "field", "机构", source),
    element("label", "field", "报告类型", select), submit,
  );
  return form;
}

function reportRow(item, search) {
  const row = link("", detailURL(item.id, search), "report-row surface");
  const meta = element("div", "tags",
    tag(reportTypes[item.report_type], "tag type-tag"), tag(versions[item.version_label]),
    element("span", "meta", item.publisher),
  );
  const arrow = element("span", "arrow", "→");
  arrow.setAttribute("aria-hidden", "true");
  row.append(
    element("div", null, meta, element("h2", null, titleOf(item)),
      element("p", "excerpt", item.summary_short || pending[item.summary_status] || "")),
    element("div", "record-side", element("span", "meta", item.published_on || item.published_period || "日期未知"), arrow),
  );
  return row;
}

function listPage(data, health, params) {
  const { items, page, page_size: pageSize, total } = data;
  const sources = health?.sources || [];
  const search = params.size ? "?" + params.toString() : "";
  const context = sources.length
    ? sources.slice(0, 3).map((item) => item.name).join(" / ") + " 等 " + sources.length + " 个来源"
    : "国际支付报告";
  const state = element("p", "source-state", scanLabel(health),
    health?.llm_configured === false ? element("span", null, " · 摘要模型未配置") : null);
  const failedNames = (health?.sources || []).filter((item) => item.source_error).map((item) => item.name);
  if (failedNames.length) state.title = failedNames.join("、");
  const header = element("header", "page-header",
    element("div", null, element("p", "context", context),
      element("h1", null, "报告库")),
    state,
  );
  const hasFilters = Boolean(params.get("q")?.trim() || params.get("report_type") || params.get("source_key"));
  const count = element("div", "list-header", element("p", "total", total + " 份报告"),
    hasFilters ? link("清除筛选", "/") : null,
  );
  const list = element("section", "result-list");
  list.setAttribute("aria-label", "报告列表");
  if (!items.length) {
    const message = hasFilters ? "没有符合条件的报告。" : "尚无报告。定时采集完成后会在这里显示。";
    list.append(element("p", "state surface", message));
  }
  for (const item of items) list.append(reportRow(item, search));
  const pageCount = Math.max(1, Math.ceil(total / pageSize));
  const pager = element("nav", "pager");
  pager.setAttribute("aria-label", "报告分页");
  function step(label, number, enabled) {
    if (!enabled) {
      const disabled = element("button", "ghost", label);
      disabled.disabled = true;
      return disabled;
    }
    const target = new URLSearchParams(params);
    target.set("page", number);
    return link(label, "/?" + target.toString(), "ghost");
  }
  if (pageCount > 1 || page > 1) {
    pager.append(step("上一页", page - 1, page > 1), element("span", null, page + " / " + pageCount),
      step("下一页", page + 1, page < pageCount));
  }
  app.replaceChildren(header, filterForm(params, sources), count, list, pager);
}

function detailPage(item, params) {
  document.title = titleOf(item) + "｜国际支付报告";
  const previous = params.get("from") || "";
  const back = link("← 返回报告库", "/" + (previous.startsWith("?") ? previous : ""), "back");
  const header = element("header", "record-header surface",
    element("div", "tags", tag(reportTypes[item.report_type], "tag type-tag"), tag(versions[item.version_label])),
    element("h1", null, titleOf(item)),
    item.title_zh ? element("p", "original-title", item.title) : null,
    element("div", "record-meta",
      element("span", "meta", item.publisher),
      element("span", "meta", item.published_on || item.published_period || "日期未知")),
  );
  const summary = element("section", "section surface", element("h2", null, "中文摘要"));
  if (item.summary_zh) {
    const basis = item.summary_basis === "abstract" ? "基于官方摘要" : "基于报告正文";
    summary.append(element("p", "basis", basis + " · 非官方中文摘要"), element("p", null, item.summary_zh));
  } else {
    summary.append(element("p", "basis", pending[item.summary_status] || "暂无摘要"));
    if (item.official_abstract_preview) {
      summary.append(element("p", "meta", "官方摘要节选"), element("p", null, item.official_abstract_preview));
    }
  }

  const reading = element("div", null, summary);
  if (item.findings.length) {
    const findings = element("ol", "findings");
    for (const finding of item.findings) {
      const reference = finding.pdf_page ? "PDF 第 " + finding.pdf_page + " 页" : finding.section || "报告发布页";
      const url = finding.source_url + (finding.pdf_page ? "#page=" + finding.pdf_page : "");
      findings.append(element("li", null, element("div", null, finding.text), link(reference, url, "citation", true)));
    }
    reading.append(element("section", "section surface", element("h2", null, "关键结论"), findings));
  }

  const links = element("ul", "links", element("li", null, link("官方报告发布页 ↗", item.publication_url, null, true)));
  for (const asset of item.assets) {
    const name = asset.role === "main" && asset.name.startsWith("PDF") ? "主报告 PDF" : asset.name;
    links.append(element("li", null, link(name + " ↗", asset.url, null, true)));
  }
  const side = element("aside", null, element("section", "section surface", element("h2", null, "原文与附件"), links));
  if (item.related_versions.length) {
    const related = element("ul", "links");
    for (const version of item.related_versions) {
      related.append(element("li", null, link(titleOf(version), detailURL(version.id, previous)),
        element("span", "meta",
          [versions[version.version_label], version.published_on || version.published_period].filter(Boolean).join("  "))));
    }
    side.append(element("section", "section surface", element("h2", null, "关联版本"), related));
  }
  app.replaceChildren(back, header, element("div", "detail-grid", reading, side));
}

async function main() {
  const params = new URLSearchParams(window.location.search);
  const detail = /^\/reports\/(\d+)\/?$/.exec(window.location.pathname);
  try {
    if (detail) {
      detailPage(await getJSON("/api/reports/" + detail[1]), params);
    } else if (window.location.pathname === "/") {
      const query = new URLSearchParams(params);
      for (const [key, value] of params) {
        if (!value.trim()) query.delete(key);
      }
      const [data, health] = await Promise.all([
        getJSON("/api/reports?" + query.toString()),
        getJSON("/api/health").catch(() => null),
      ]);
      listPage(data, health, params);
    } else {
      const error = new Error("页面不存在");
      error.status = 404;
      throw error;
    }
  } catch (error) {
    const missing = error.status === 404;
    const message = missing ? "没有找到该报告或页面。" : "暂时无法读取报告。请刷新页面重试。";
    app.replaceChildren(link("← 返回报告库", "/", "back"), element("p", "state error surface", message));
  } finally {
    app.setAttribute("aria-busy", "false");
  }
}

main();
