export const auditView = `
<section class="view audit" v-if="tab===9">
  <header class="view-head"><h2>操作审计</h2><p class="muted">关闸、出清、封存、拓扑切换与争用留痕</p></header>
  <div class="toolbar">
    <label class="muted">拓扑动作过滤
      <select v-model="auditKind">
        <option value="">全部</option>
        <option value="topology">拓扑切换</option>
        <option value="contention">争用失败</option>
        <option value="clearing">出清与封存</option>
      </select>
    </label>
  </div>
  <ul class="audit-feed">
    <li v-for="a in filteredAudit" :key="a.id" :class="auditTagClass(a)">
      <time>{{ a.created_at }}</time>
      <strong>{{ a.actor }}</strong>
      <span>{{ a.action }}</span>
      <code>{{ a.target }}</code>
      <span class="audit-detail" v-if="a.detail_json">{{ auditDetail(a) }}</span>
    </li>
  </ul>
</section>`;
