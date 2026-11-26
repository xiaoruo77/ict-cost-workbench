/* Operator-installed costing plugins, using the existing workbench session. */
const V2_COST_API = "/api/v2/costing";

function v2FileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",", 2)[1]);
    reader.onerror = () => reject(new Error("无法读取来源文件"));
    reader.readAsDataURL(file);
  });
}

async function v2CostRequest(path, body) {
  const answer = await api(V2_COST_API + path,
    body === undefined ? {} : { method: "POST", body });
  if (answer._error) throw new Error(answer._error);
  return answer;
}

function V2PluginWorkspace() {
  const [plugins, setPlugins] = useState([]);
  const [datasets, setDatasets] = useState([]);
  const [plugin, setPlugin] = useState("");
  const [schema, setSchema] = useState(null);
  const [files, setFiles] = useState([]);
  const [mapping, setMapping] = useState(null);
  const [period, setPeriod] = useState(new Date().toISOString().slice(0, 7));
  const [scenario, setScenario] = useState("actual");
  const [label, setLabel] = useState("");
  const [dataset, setDataset] = useState("");
  const [snapshot, setSnapshot] = useState(null);
  const [snapshotId, setSnapshotId] = useState("");
  const [review, setReview] = useState(null);
  const [evidenceId, setEvidenceId] = useState("");
  const [periodSnapshotIds, setPeriodSnapshotIds] = useState("");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const importKey = useRef(null);

  const refreshDatasets = async preferred => {
    const response = await v2CostRequest("/datasets");
    const rows = response.datasets || [];
    setDatasets(rows);
    setDataset(current => rows.some(row => row.dataset_id === preferred) ? preferred
      : rows.some(row => row.dataset_id === current) ? current : (rows[0]?.dataset_id || ""));
  };
  const run = async (activity, operation) => {
    if (busy) return;
    setBusy(activity);
    setError("");
    setNotice("");
    try { await operation(); }
    catch (problem) { setError(problem.message); }
    finally { setBusy(""); }
  };
  useEffect(() => {
    let active = true;
    setBusy("读取工作区");
    Promise.all([v2CostRequest("/plugins"), v2CostRequest("/datasets")])
      .then(([installed, stored]) => {
        if (!active) return;
        const available = installed.plugins || [];
        setPlugins(available);
        setPlugin(available[0]?.id || available[0]?.plugin_id || "");
        setDatasets(stored.datasets || []);
        setDataset(stored.datasets?.[0]?.dataset_id || "");
      })
      .catch(problem => { if (active) setError(problem.message); })
      .finally(() => { if (active) setBusy(""); });
    return () => { active = false; };
  }, []);
  useEffect(() => {
    let active = true;
    setSchema(null);
    if (plugin) {
      v2CostRequest("/plugins/" + encodeURIComponent(plugin))
        .then(value => { if (active) setSchema({ value }); })
        .catch(problem => { if (active) setSchema({ error: problem.message }); });
    }
    return () => { active = false; };
  }, [plugin]);

  function prepareImport(save) {
    return run(save ? "导入数据" : "校验数据", async () => {
      if (!plugin || !period || !files.length) throw new Error("请选择插件、期间和来源 CSV");
      if (files.length > 16 || files.reduce((size, file) => size + file.size, 0) > 10 * 1024 * 1024)
        throw new Error("最多选择 16 份 CSV，合计不超过 10 MiB");
      const keys = files.map(file => file.name.replace(/\.csv$/i, ""));
      if (keys.some((key, index) => !/^[A-Za-z0-9_-]{1,40}$/.test(key) || !/\.csv$/i.test(files[index].name))
          || new Set(keys.map(key => key.toLowerCase())).size !== keys.length)
        throw new Error("CSV 文件名去掉后缀后须为 1–40 位英文字母、数字、下划线或连字符，且互不重复");
      const encoded = await Promise.all(files.map(v2FileBase64));
      const payload = { plugin_id: plugin, period, scenario,
        files_base64: Object.fromEntries(keys.map((key, index) => [key, encoded[index]])) };
      if (mapping && schema?.value?.mapping?.allow_user_schema) {
        if (mapping.size > 256 * 1024) throw new Error("字段映射超过 256 KiB");
        try { payload.schema = JSON.parse(await mapping.text()); }
        catch { throw new Error("字段映射须为有效的 JSON 文件"); }
      }
      if (save) {
        if (!importKey.current) importKey.current = crypto.randomUUID();
        payload.idempotency_key = importKey.current;
        payload.label = label;
        const imported = await v2CostRequest("/datasets", payload);
        const id = imported.dataset_id || imported.dataset?.dataset_id;
        await refreshDatasets(id);
        setNotice("已将数据导入个人工作区");
      } else {
        const result = await v2CostRequest("/datasets/validate", payload);
        if (result.valid === false || result.ok === false) {
          setReview({ title: "校验详情", value: result });
          throw new Error("数据校验未通过");
        }
        setNotice("数据校验通过");
      }
    });
  }

  function showSnapshot(value) {
    setSnapshot(value);
    setSnapshotId(value.analysis_id);
    setReview(null);
    setEvidenceId(value.evidence?.[0]?.evidence_id || "");
  }
  const analyze = () => run("执行核算", async () => {
    if (!dataset) throw new Error("请选择个人数据集");
    showSnapshot(await v2CostRequest("/analyses", { dataset_id: dataset }));
  });
  const loadSnapshot = () => run("打开快照", async () => {
    if (!/^[0-9a-f]{32}$/.test(snapshotId)) throw new Error("请输入有效的 32 位快照编号");
    showSnapshot(await v2CostRequest("/analyses/" + encodeURIComponent(snapshotId)));
  });

  const compare = () => run("核算期间对比", async () => {
    const ids = periodSnapshotIds.trim().split(/[\s,，]+/).filter(Boolean);
    const analysisIds = [snapshot.analysis_id, ...ids];
    if (analysisIds.length < 2 || analysisIds.length > 24 ||
        analysisIds.some(id => !/^[0-9a-f]{32}$/.test(id)) ||
        new Set(analysisIds).size !== analysisIds.length)
      throw new Error("请输入 1–23 个与当前不同且互不重复的快照编号");
    const trend = await v2CostRequest("/analyses/compare-periods", { analysis_ids: analysisIds });
    setReview({ title: "核算期间对比", trend });
  });

  const result = snapshot?.result;
  const scope = snapshot?.context || {};
  const scenarioLabel = { actual: "实际", budget: "预算", standard: "标准", forecast: "预测" };
  const snapshotPath = snapshot ? "/analyses/" + encodeURIComponent(snapshot.analysis_id) : "";
  const revisionQuery = snapshot ? "revision=" + encodeURIComponent(snapshot.revision) : "";
  const report = format => V2_COST_API + snapshotPath + "/report?" + revisionQuery + "&format=" + format;
  const openReview = (route, title, query = "") => run(title, async () => {
    const value = await v2CostRequest(snapshotPath + "/" + route + "?" + revisionQuery + query);
    setReview({ title, value });
  });
  const costStructure = Object.entries(snapshot?.charts?.cost_structure || {}).slice(0, 20);
  const chartScale = Math.max(1, ...costStructure.map(([, value]) => Math.abs(Number(value)) || 0));

  return html`
    <div class="v2-plugin-workspace">
      <${WorkbenchPageHeading} title="插件工作区"
        description="按插件规则校验和导入来源，再从同一份核算快照核对成本、差异与凭证。" />
      <section class="wb-card">
        <div class="wb-card-head"><h2>数据接入</h2></div>
        <fieldset class="v2-fields" disabled=${!!busy} onChange=${() => { importKey.current = null; }}>
          <label>插件<select aria-label="插件" value=${plugin} onChange=${event => {
            setMapping(null); setSchema(null); setPlugin(event.target.value);
          }}>
            ${plugins.length ? plugins.map(item => {
              const id = item.id || item.plugin_id;
              return html`<option value=${id} key=${id}>${item.name || item.label || id} ${item.version || item.plugin_version || ""}</option>`;
            }) : html`<option value="">暂无已启用插件</option>`}
          </select></label>
          <label>核算期间<input type="month" value=${period} onChange=${event => setPeriod(event.target.value)} /></label>
          <label>核算情景<select aria-label="核算情景" value=${scenario} onChange=${event => setScenario(event.target.value)}>
            ${Object.entries(scenarioLabel).map(([id, name]) => html`<option key=${id} value=${id}>${name}</option>`)}
          </select></label>
          <label>数据集名称<input type="text" maxLength="120" value=${label} onChange=${event => setLabel(event.target.value)} /></label>
          <label>来源 CSV<input type="file" accept=".csv,text/csv" multiple
            onChange=${event => setFiles(Array.from(event.target.files))} /></label>
          ${schema?.value?.mapping?.allow_user_schema ? html`<label>字段映射 JSON<input type="file" accept=".json,application/json"
            onChange=${event => setMapping(event.target.files[0] || null)} /></label>` : null}
        </fieldset>
        ${schema?.value ? html`<details><summary>查看插件的数据规范</summary>
          <pre class="costing-audit">${JSON.stringify(schema.value, null, 2)}</pre></details>` : null}
        ${schema?.error ? html`<p class="msg err" role="alert">${schema.error}</p>` : null}
        <div class="wb-actions v2-actions">
          <button type="button" class="btn" disabled=${!!busy || !plugin} onClick=${() => prepareImport(false)}>校验数据</button>
          <button type="button" class="btn primary" disabled=${!!busy || !plugin} onClick=${() => prepareImport(true)}>导入个人工作区</button>
        </div>
      </section>
      <section class="wb-card">
        <div class="wb-card-head"><h2>成本核算</h2></div>
        <div class="v2-fields">
          <label>个人数据集<select aria-label="个人数据集" disabled=${!!busy} value=${dataset} onChange=${event => setDataset(event.target.value)}>
            ${datasets.length ? datasets.map(row => html`<option key=${row.dataset_id} value=${row.dataset_id}>
              ${row.label || row.dataset_id} · ${row.period} · ${scenarioLabel[row.scenario] || row.scenario}
            </option>`) : html`<option value="">尚无个人数据</option>`}
          </select></label>
          <label>历史快照编号<input type="text" disabled=${!!busy} value=${snapshotId} maxLength="32"
            onChange=${event => setSnapshotId(event.target.value.trim())} /></label>
        </div>
        <div class="wb-actions v2-actions">
          <button type="button" class="btn primary" disabled=${!!busy || !dataset} onClick=${analyze}>执行核算</button>
          <button type="button" class="btn" disabled=${!!busy || !snapshotId} onClick=${loadSnapshot}>打开快照</button>
        </div>
      </section>
      ${busy || notice ? html`<p class="msg" role="status">${busy ? busy + "…" : notice}</p>` : null}
      ${error ? html`<p class="msg err" role="alert">${error}</p>` : null}
      ${result ? html`
        <section class="wb-card">
          <div class="wb-card-head"><div><h2>核算快照</h2>
            <p>${result.period} · ${scenarioLabel[result.scenario] || result.scenario} · ${result.currency}
              · 规则版本 ${scope.plugin_version || "—"}</p></div></div>
          <dl class="v2-summary">
            <div><dt>总成本</dt><dd>${result.totals?.total_cost ?? "—"}</dd></div>
            <div><dt>账簿平衡</dt><dd>${result.ledger_reconciled ? "通过" : "需核对"}</dd></div>
            <div><dt>分摊记录</dt><dd>${result.allocations?.length ?? "—"}</dd></div>
            <div><dt>追溯凭证</dt><dd>${snapshot.evidence?.length ?? "—"}</dd></div>
          </dl>
          <div class="v2-table-scroll"><table class="v2-results-table">
            <thead><tr><th scope="col">成本对象</th><th scope="col">总成本</th>
              <th scope="col">直接成本</th><th scope="col">分摊转入</th><th scope="col">单位成本</th></tr></thead>
            <tbody>${(result.objects || []).map(row => html`<tr key=${row.object_id}>
              <th scope="row">${row.name || row.object_id}</th><td>${row.total_cost}</td>
              <td>${row.direct_cost}</td><td>${row.allocated_in}</td><td>${row.unit_cost ?? "—"}</td>
            </tr>`)}</tbody>
          </table></div>
          ${costStructure.length ? html`<div class="v2-cost-chart"><h3>成本构成</h3>
            ${costStructure.map(([item, amount]) => html`<div class="v2-chart-row" key=${item}>
              <span>${item}</span><meter aria-label=${item} min="0" max=${chartScale} value=${Math.abs(Number(amount)) || 0}></meter>
              <span>${amount}</span>
            </div>`)}
          </div>` : null}
          <details>
            <summary>对比多个核算期间</summary>
            <div class="v2-fields v2-evidence-fields">
              <label>其他期间的快照编号<input type="text" maxLength="820" disabled=${!!busy}
                placeholder="多个编号用逗号或空格分隔" value=${periodSnapshotIds}
                onChange=${event => setPeriodSnapshotIds(event.target.value)} /></label>
              <button type="button" class="btn" disabled=${!!busy || !periodSnapshotIds.trim()} onClick=${compare}>对比期间</button>
            </div>
          </details>
          <p class="v2-revision">快照 <code>${snapshot.analysis_id}</code> · 修订 <code>${snapshot.revision}</code></p>
          <div class="wb-actions v2-actions">
            <button type="button" class="btn" disabled=${!!busy} onClick=${() => openReview("variance", "预算与标准差异")}>预算与标准差异</button>
            <button type="button" class="btn" disabled=${!!busy} onClick=${() => openReview("anomalies", "异常与数据质量")}>异常与数据质量</button>
            ${["json", "xlsx", "docx", "pdf"].map(format => html`<a class="btn" key=${format} href=${report(format)}>导出 ${format.toUpperCase()}</a>`)}
          </div>
          ${snapshot.evidence?.length ? html`<div class="v2-fields v2-evidence-fields">
            <label>原始凭证<select aria-label="原始凭证" disabled=${!!busy} value=${evidenceId} onChange=${event => setEvidenceId(event.target.value)}>
              ${snapshot.evidence.map(item => html`<option key=${item.evidence_id} value=${item.evidence_id}>
                ${item.source_uri || item.evidence_id} ${item.selector || ""}
              </option>`)}
            </select></label>
            <button type="button" class="btn" disabled=${!!busy || !evidenceId}
              onClick=${() => openReview("evidence", "原始凭证", "&evidence_id=" + encodeURIComponent(evidenceId))}>查看凭证</button>
          </div>` : null}
        </section>` : null}
      ${review ? html`<section class="wb-card"><div class="wb-card-head"><h2>${review.title}</h2></div>
        ${review.trend ? html`
          <div class="v2-table-scroll"><table class="v2-results-table">
            <thead><tr><th scope="col">期间</th><th scope="col">总成本（${review.trend.currency}）</th>
              <th scope="col">较上月增减</th></tr></thead>
            <tbody>${review.trend.rows.map(row => html`<tr key=${row.period}>
              <th scope="row">${row.period}</th><td>${row.total_cost}</td>
              <td>${row.change_from_prior_month ?? "—"}</td>
            </tr>`)}</tbody>
          </table></div>` : html`<pre class="costing-audit">${JSON.stringify(review.value, null, 2)}</pre>`}
      </section>` : null}
    </div>`;
}
