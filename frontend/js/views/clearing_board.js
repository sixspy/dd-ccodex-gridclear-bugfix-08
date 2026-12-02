export const clearingBoardView = `
<section class="view clearing-board" v-if="tab===0">
  <header class="view-head"><h2>出清看板</h2><p class="muted">边际电价、叠供阶梯与拓扑就绪核验</p></header>
  <div class="toolbar">
    <select v-model.number="selectedPeriod" @change="loadPeriodBoard">
      <option v-for="p in periods" :key="p.id" :value="p.id">{{ p.trade_date }} {{ p.period_code }}</option>
    </select>
    <button class="btn accent" v-if="canDispatch" @click="doCloseGate">关申报闸</button>
    <button class="btn" v-if="canDispatch" @click="doFormalRun">正式出清</button>
    <button class="btn ghost" v-if="canDispatch" @click="doTrialRun">试算出清</button>
    <button class="btn" v-if="canDispatch" @click="doSealLatest">封存最近快照</button>
  </div>
  <article class="topo-gate" v-if="board && board.topology" :class="board.topology.ready ? 'ok' : 'blocked'">
    <h3>拓扑就绪门 <span class="pill" :class="board.topology.ready ? 'formal' : 'locked'">{{ topoPhaseLabel }}</span></h3>
    <p v-if="board.topology.ready" class="hint">拓扑已就绪，正式出清可落库。</p>
    <p v-else class="topo-alert">
      拓扑切换未完成：拓扑桥接空桩（cim_topology_bridge）仍是 {{ board.topology.bridge.state }}，
      正式出清整笔拒写、正式结果不落新行。
    </p>
    <div class="topo-grid">
      <div><label>就绪位</label><strong :class="board.topology.ready_flag ? 'flag-on' : 'flag-off'">{{ board.topology.ready_flag ? 'True' : 'False' }}</strong></div>
      <div><label>就绪位输入戳</label><code>{{ shortStamp(board.topology.ready_input_stamp) }}</code></div>
      <div><label>当前演算输入戳</label><code>{{ shortStamp(board.topology.current_input_stamp) }}</code></div>
      <div><label>同窗核对</label><strong :class="board.topology.stamp_match ? 'flag-on' : 'flag-off'">{{ board.topology.stamp_match ? '同窗' : '不同窗' }}</strong></div>
      <div><label>拓扑版本</label><strong>v{{ board.topology.version }}</strong></div>
      <div><label>切换互斥</label><strong>{{ board.topology.mutex_held ? '占用中' : '空闲' }}<small class="muted"> · {{ board.topology.mutex_key }}</small></strong></div>
    </div>
    <div class="topo-actions" v-if="canDispatch">
      <button class="btn sm" @click="doTopologySwitch">发起拓扑切换</button>
      <button class="btn sm ghost" @click="doTopologyRelease">释放互斥</button>
    </div>
  </article>
  <div class="kpi-grid" v-if="board">
    <motion-card v-for="k in boardKpis" :key="k.label" :label="k.label" :value="k.value"/>
  </div>
  <svg class="merit-svg" viewBox="0 0 480 200" v-if="meritPolyline">
    <polyline :points="meritPolyline" fill="none" stroke="#48f2b5" stroke-width="2"/>
  </svg>
  <table class="data-table"><thead><tr><th>时间</th><th>模式</th><th>边际价</th><th>出清量</th><th>拓扑版本</th></tr></thead>
    <tbody><tr v-for="r in clearingRuns" :key="r.id"><td>{{r.created_at}}</td><td>{{r.run_mode}}</td><td class="num">{{r.marginal_price}}</td><td class="num">{{r.total_cleared_mwh}}</td><td><code>{{ runTopology(r) }}</code></td></tr></tbody>
  </table>
</section>`;
