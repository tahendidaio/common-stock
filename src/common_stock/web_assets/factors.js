const list=document.querySelector("#factor-list"),count=document.querySelector("#factor-count");
const element=(tag,className,text)=>{const item=document.createElement(tag);if(className)item.className=className;if(text!==undefined)item.textContent=text;return item};
function cell(label,className=""){const wrapper=element("div",`factor-cell ${className}`.trim());wrapper.append(element("span","",label));return wrapper}
function outputDirection(value){return value===null?"未指定":value?"越高越优":"越低越优"}
function parameterMeta(parameter){const parts=[];if(parameter.default!==null)parts.push(`默认 ${parameter.default}`);if(parameter.minimum!==null||parameter.maximum!==null)parts.push(`范围 ${parameter.minimum??"—"}–${parameter.maximum??"—"}`);return parts.join(" · ")}
function renderParameters(target,parameters,detail=false){
  if(!parameters.length){target.append(element("p","factor-description","无参数"));return}
  parameters.forEach(parameter=>{
    const row=element("div",detail?"parameter-detail":"parameter-card");
    const title=element("div","parameter-title");
    title.append(element("code","",parameter.name),element("strong","",parameter.display_name||parameter.name));
    row.append(title,element("p","",parameter.description||"未提供参数说明"));
    const meta=parameterMeta(parameter);if(meta)row.append(element("small","",meta));
    target.append(row);
  });
}
function renderFactor(item){
  const row=element("article","factor-row");
  const identity=cell("因子","factor-identity");identity.append(element("h2","",item.display_name),element("p","factor-description",item.description||"未提供说明"));
  const logic=cell("逻辑","factor-logic");logic.append(element("p","logic-copy",item.logic_template||"未提供中文逻辑说明"));
  const parameters=cell("参数","factor-parameters");renderParameters(parameters,item.parameters);
  const output=cell("输出","factor-output");output.append(element("p","output-copy",item.output_description||"未提供输出说明"),element("p","output-example",item.output_example||"未提供输出示例"));
  const action=element("div","factor-action");const link=element("a","detail-link","查看详情");link.href=`/factors/${encodeURIComponent(item.factor_id)}/${item.version}`;action.append(link);
  row.append(identity,logic,parameters,output,action);return row;
}
function addPair(target,key,value){target.append(element("dt","",key),element("dd","",String(value)))}
function renderDetail(item){
  document.querySelector("#detail-name").textContent=item.display_name;
  document.querySelector("#detail-description").textContent=item.description||"未提供额外说明";
  document.querySelector("#detail-logic").textContent=item.logic_template||"未提供中文逻辑说明";
  const parameters=document.querySelector("#detail-parameters");parameters.replaceChildren();renderParameters(parameters,item.parameters,true);
  document.querySelector("#detail-output-description").textContent=item.output_description||"未提供输出说明";
  document.querySelector("#detail-output-example").textContent=item.output_example||"未提供输出示例";
  const identity=document.querySelector("#detail-identity");identity.replaceChildren();addPair(identity,"因子 ID",item.factor_id);addPair(identity,"版本",item.version);addPair(identity,"数值类型",item.output.type);
  const fields=document.querySelector("#detail-fields");fields.replaceChildren();fields.append(element("strong","audit-heading","输入字段口径"));if(!item.input_fields.length)fields.append(element("p","factor-description","未声明输入字段"));item.input_fields.forEach(field=>fields.append(element("code","",field)));
  const output=document.querySelector("#detail-output");output.replaceChildren();addPair(output,"输出单位",item.output.unit||"无");addPair(output,"运行频率",item.output.frequency);addPair(output,"排序方向",outputDirection(item.output.higher_is_better));
  const availability=document.querySelector("#detail-availability");availability.replaceChildren();addPair(availability,"可用时点",item.available_at);addPair(availability,"回看窗口",item.lookback);addPair(availability,"支持市场",item.supported_markets.join(" · ")||"通用");
}
async function fetchJson(url){const response=await fetch(url,{headers:{Accept:"application/json"}});const data=await response.json();if(!response.ok)throw new Error(data.error||"因子库读取失败");return data}
async function boot(){
  try{
    const match=location.pathname.match(/^\/factors\/([a-z][a-z0-9._-]{0,127})\/([1-9][0-9]*)$/);
    if(match){document.querySelector("#factor-library-view").hidden=true;document.querySelector("#factor-detail-view").hidden=false;const data=await fetchJson(`/api/factors/${encodeURIComponent(match[1])}/${match[2]}`);renderDetail(data.item);return}
    const data=await fetchJson("/api/factors");count.textContent=`${data.count} 个可用因子`;list.replaceChildren();if(!data.count){const empty=element("div","factor-empty");empty.append(element("strong","","当前没有已注册因子"),element("p","","因子通过代码插件注册，不在页面创建或编辑。后续新增并注册后，这里会自动显示其逻辑、参数与输出说明。"),element("p","factor-code","FACTOR_REGISTRY · 0 REGISTERED"));list.append(empty);return}data.items.forEach(item=>list.append(renderFactor(item)));
  }catch(error){const visible=document.querySelector("#factor-detail-view").hidden?list:document.querySelector("#factor-detail-view");const empty=element("div","factor-empty");empty.append(element("strong","","无法读取因子定义"),element("p","",error.message));visible.replaceChildren(empty)}
}
boot();
