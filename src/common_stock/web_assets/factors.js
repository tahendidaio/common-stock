const list=document.querySelector("#factor-list"),count=document.querySelector("#factor-count");
const element=(tag,className,text)=>{const item=document.createElement(tag);if(className)item.className=className;if(text!==undefined)item.textContent=text;return item};
function cell(label,className=""){const wrapper=element("div",`factor-cell ${className}`.trim());wrapper.append(element("span","",label));return wrapper}
function outputDirection(value){return value===null?"未指定":value?"越高越优":"越低越优"}
function parameterMeta(parameter){const parts=[];if(parameter.default!==null)parts.push(`默认 ${parameter.default}`);if(parameter.minimum!==null||parameter.maximum!==null)parts.push(`范围 ${parameter.minimum??"-"}-${parameter.maximum??"-"}`);return parts.join(" / ")}
function renderParameters(target,parameters,detail=false){
  if(!parameters.length){target.append(element("p","factor-description","无参数"));return}
  parameters.forEach(parameter=>{
    const row=element("div",detail?"parameter-detail":"parameter-card"),title=element("div","parameter-title");
    title.append(element("code","",parameter.name),element("strong","",parameter.display_name||parameter.name));
    row.append(title,element("p","",parameter.description||"未提供参数说明"));
    const meta=parameterMeta(parameter);if(meta)row.append(element("small","",meta));target.append(row);
  });
}
function renderFactor(item){
  const row=element("article","factor-row");
  const identity=cell("因子","factor-identity"),title=element("div","factor-title-line");
  title.append(element("h2","",item.display_name),element("span",`factor-source ${item.source_type==="database_python"?"is-database":""}`,item.source_type==="database_python"?"数据库 Python":"代码内置"));
  identity.append(title,element("p","factor-description",item.description||"未提供说明"));
  const logic=cell("逻辑","factor-logic");logic.append(element("p","logic-copy",item.logic_template||"未提供中文逻辑说明"));
  const parameters=cell("参数","factor-parameters");renderParameters(parameters,item.parameters);
  const output=cell("输出","factor-output");output.append(element("p","output-copy",item.output_description||"未提供输出说明"),element("p","output-example",item.output_example||"未提供输出示例"));
  const action=element("div","factor-action"),link=element("a","detail-link","查看详情");link.href=`/factors/${encodeURIComponent(item.factor_id)}/${item.version}`;action.append(link);
  row.append(identity,logic,parameters,output,action);return row;
}
function addPair(target,key,value){target.append(element("dt","",key),element("dd","",String(value)))}
function renderDetail(item){
  document.querySelector("#detail-name").textContent=item.display_name;
  document.querySelector("#detail-description").textContent=item.description||"未提供额外说明";
  document.querySelector("#detail-logic").textContent=item.logic_template||"未提供中文逻辑说明";
  document.querySelector("#detail-source").textContent=item.source_type==="database_python"?"数据库 Python":"代码内置";
  const edit=document.querySelector("#detail-edit");if(item.editable){edit.hidden=false;edit.href=`/factors/${encodeURIComponent(item.factor_id)}/${item.version}/edit`}
  const parameters=document.querySelector("#detail-parameters");parameters.replaceChildren();renderParameters(parameters,item.parameters,true);
  document.querySelector("#detail-output-description").textContent=item.output_description||"未提供输出说明";
  document.querySelector("#detail-output-example").textContent=item.output_example||"未提供输出示例";
  const identity=document.querySelector("#detail-identity");identity.replaceChildren();addPair(identity,"因子 ID",item.factor_id);addPair(identity,"版本",item.version);addPair(identity,"数值类型",item.output.type);addPair(identity,"定义来源",item.source_type==="database_python"?"SQLite Python":"项目代码");
  const fields=document.querySelector("#detail-fields");fields.replaceChildren();fields.append(element("strong","audit-heading","输入字段口径"));if(!item.input_fields.length)fields.append(element("p","factor-description","未声明输入字段"));item.input_fields.forEach(field=>fields.append(element("code","",field)));
  const output=document.querySelector("#detail-output");output.replaceChildren();addPair(output,"输出单位",item.output.unit||"无");addPair(output,"运行频率",item.output.frequency);addPair(output,"排序方向",outputDirection(item.output.higher_is_better));
  const availability=document.querySelector("#detail-availability");availability.replaceChildren();addPair(availability,"可用时点",item.available_at);addPair(availability,"回看窗口",item.lookback);addPair(availability,"支持市场",item.supported_markets.join(" / ")||"通用");
}
async function fetchJson(url,options={}){const response=await fetch(url,{headers:{Accept:"application/json","Content-Type":"application/json",...(options.headers||{})},...options});const data=await response.json();if(!response.ok)throw new Error(data.error||"请求失败");return data}
function jsonValue(id,label){try{return JSON.parse(document.querySelector(id).value)}catch(error){throw new Error(`${label}不是有效 JSON: ${error.message}`)}}
function directionValue(){const value=document.querySelector("#factor-direction").value;return value==="null"?null:value==="true"}
function collectDefinition(){
  return{
    factor_id:document.querySelector("#factor-id").value.trim(),display_name:document.querySelector("#factor-name").value.trim(),description:document.querySelector("#factor-description").value.trim(),source_code:document.querySelector("#factor-source").value,
    parameters:jsonValue("#factor-parameters","参数定义"),lookback:document.querySelector("#factor-lookback").value.trim(),input_fields:document.querySelector("#factor-inputs").value.split(",").map(value=>value.trim()).filter(Boolean),
    output:{type:"number",unit:document.querySelector("#factor-unit").value.trim()||null,higher_is_better:directionValue(),frequency:document.querySelector("#factor-frequency").value.trim()},available_at:document.querySelector("#factor-available").value.trim(),logic_template:document.querySelector("#factor-logic").value.trim(),output_description:document.querySelector("#factor-output-description").value.trim(),output_example:document.querySelector("#factor-output-example").value.trim(),
  };
}
const DEFAULT_SOURCE=`def lookback(params):
    return int(params.get("period", 20))


def compute(bars, params):
    period = lookback(params)
    if len(bars) < period:
        return None
    values = [bar["close"] for bar in bars[-period:]]
    if any(value is None for value in values):
        return None
    return sum(float(value) for value in values) / period
`;
function defaultParameters(){return[{name:"period",type:"integer",display_name:"计算周期（交易日）",description:"窗口包含决策日当日。",required:false,default:20,minimum:1,maximum:500}]}
function defaultTestParams(parameters){return Object.fromEntries(parameters.map(item=>[item.name,item.default]))}
function populateEditor(item){
  document.querySelector("#factor-id").value=item.factor_id;document.querySelector("#factor-id").readOnly=true;
  document.querySelector("#factor-name").value=item.display_name;document.querySelector("#factor-description").value=item.description||"";document.querySelector("#factor-logic").value=item.logic_template||"";document.querySelector("#factor-lookback").value=item.lookback||"由参数决定";document.querySelector("#factor-direction").value=String(item.output.higher_is_better);document.querySelector("#factor-unit").value=item.output.unit||"";document.querySelector("#factor-frequency").value=item.output.frequency||"daily";document.querySelector("#factor-available").value=item.available_at||"session_close";document.querySelector("#factor-inputs").value=item.input_fields.join(", ");document.querySelector("#factor-parameters").value=JSON.stringify(item.parameters,null,2);document.querySelector("#factor-output-description").value=item.output_description||"";document.querySelector("#factor-output-example").value=item.output_example||"";document.querySelector("#factor-source").value=item.source_code||DEFAULT_SOURCE;document.querySelector("#test-params").value=JSON.stringify(defaultTestParams(item.parameters),null,2);
}
function initializeNewEditor(){const parameters=defaultParameters();document.querySelector("#factor-parameters").value=JSON.stringify(parameters,null,2);document.querySelector("#test-params").value=JSON.stringify(defaultTestParams(parameters),null,2);document.querySelector("#factor-source").value=DEFAULT_SOURCE;document.querySelector("#factor-logic").value="最近 {period} 个交易日收盘价的算术平均值";document.querySelector("#factor-output-description").value="输出最近窗口的平均收盘价。";document.querySelector("#factor-output-example").value="period=20 时返回最近 20 个交易日的平均收盘价。"}
function installEditorInteractions(){
  const source=document.querySelector("#factor-source");source.addEventListener("keydown",event=>{if(event.key!=="Tab")return;event.preventDefault();const start=source.selectionStart,end=source.selectionEnd;source.setRangeText("    ",start,end,"end")});
  document.querySelector("#test-factor").addEventListener("click",async()=>{const button=document.querySelector("#test-factor"),result=document.querySelector("#factor-test-result");button.disabled=true;result.className="factor-test-result is-running";result.textContent="正在运行真实行情测试";try{const data=await fetchJson("/api/factors/test",{method:"POST",body:JSON.stringify({definition:collectDefinition(),symbol:document.querySelector("#test-symbol").value.trim(),decision_date:document.querySelector("#test-date").value,params:jsonValue("#test-params","测试参数")})});const item=data.result;result.className="factor-test-result is-success";result.textContent=`结果 ${item.value===null?"None":item.value}\n回看 ${item.lookback} 根，实际读取 ${item.bars_loaded} 根\n${item.symbol} / ${item.decision_date}`}catch(error){result.className="factor-test-result is-error";result.textContent=error.message}finally{button.disabled=false}});
  document.querySelector("#factor-editor").addEventListener("submit",async event=>{event.preventDefault();const button=document.querySelector("#save-factor"),status=document.querySelector("#factor-editor-status");button.disabled=true;status.className="is-running";status.textContent="正在检查并发布";try{const data=await fetchJson("/api/factors",{method:"POST",body:JSON.stringify(collectDefinition())});status.className="is-success";status.textContent=`已发布 ${data.item.factor_id}@${data.item.version}`;location.href=`/factors/${encodeURIComponent(data.item.factor_id)}/${data.item.version}`}catch(error){status.className="is-error";status.textContent=error.message;button.disabled=false}});
}
async function initializeLatestDate(){try{const data=await fetchJson("/api/workspace-summary");if(data.latest_trade_date)document.querySelector("#test-date").value=data.latest_trade_date}catch(error){return}}
async function boot(){
  try{
    const detailMatch=location.pathname.match(/^\/factors\/([a-z][a-z0-9._-]{0,127})\/([1-9][0-9]*)$/),editMatch=location.pathname.match(/^\/factors\/([a-z][a-z0-9._-]{0,127})\/([1-9][0-9]*)\/edit$/),isNew=location.pathname==="/factors/new";
    if(isNew||editMatch){document.querySelector("#factor-library-view").hidden=true;document.querySelector("#factor-editor-view").hidden=false;if(editMatch){const data=await fetchJson(`/api/factors/${encodeURIComponent(editMatch[1])}/${editMatch[2]}`);if(!data.item.editable)throw new Error("代码内置因子不能在页面修改");document.querySelector("#editor-title").textContent=`${data.item.display_name}的新版本`;document.querySelector("#editor-version").textContent=`基于版本 ${data.item.version}`;populateEditor(data.item)}else initializeNewEditor();installEditorInteractions();initializeLatestDate();return}
    if(detailMatch){document.querySelector("#factor-library-view").hidden=true;document.querySelector("#factor-detail-view").hidden=false;const data=await fetchJson(`/api/factors/${encodeURIComponent(detailMatch[1])}/${detailMatch[2]}`);renderDetail(data.item);return}
    const data=await fetchJson("/api/factors");count.textContent=`${data.count} 个可用因子`;list.replaceChildren();if(!data.count){const empty=element("div","factor-empty");empty.append(element("strong","","当前没有可用因子"),element("p","","点击新增因子，直接编写并发布当前市场的 Python 因子。"));list.append(empty);return}data.items.forEach(item=>list.append(renderFactor(item)));
  }catch(error){const editor=document.querySelector("#factor-editor-view"),visible=!editor.hidden?editor:(document.querySelector("#factor-detail-view").hidden?list:document.querySelector("#factor-detail-view")),empty=element("div","factor-empty");empty.append(element("strong","","无法打开因子页面"),element("p","",error.message));visible.replaceChildren(empty)}
}
boot();
