export const stubsView = `
<section class="view stubs" v-if="tab===8">
  <header class="view-head"><h2>外部桥接空桩</h2><p class="muted">SCADA 表计与 CIM 拓扑尚未接入</p></header>
  <div class="stub-panels">
    <article class="stub-card">
      <h3>SCADA 表计桥</h3>
      <p>拉取现场表计数据将用于偏差校核，当前返回 501。</p>
      <button class="btn" v-if="canDispatch" @click="tryScada">试拉表计</button>
      <p class="err" v-if="stubErr">{{ stubErr }}</p>
    </article>
    <article class="stub-card">
      <h3>CIM 拓扑桥（拓扑桥接空桩 cim_topology_bridge）</h3>
      <p>电网节点与断面阻塞模型同步留空，查询返回 501；拓扑切换因此无法完成。</p>
      <p class="topo-alert">切换中禁出清：就绪位与演算输入戳须同窗，空桩半成品不得进价区。</p>
      <div class="topo-grid" v-if="board && board.topology">
        <div><label>桥接状态</label><strong class="flag-off">{{ board.topology.bridge.state }}</strong></div>
        <div><label>拓扑版本</label><strong>v{{ board.topology.version }}</strong></div>
        <div><label>就绪位</label><strong :class="board.topology.ready_flag ? 'flag-on' : 'flag-off'">{{ board.topology.ready_flag ? 'True' : 'False' }}</strong></div>
        <div><label>就绪位输入戳</label><code>{{ shortStamp(board.topology.ready_input_stamp) }}</code></div>
        <div><label>当前演算输入戳</label><code>{{ shortStamp(board.topology.current_input_stamp) }}</code></div>
        <div><label>同窗核对</label><strong :class="board.topology.stamp_match ? 'flag-on' : 'flag-off'">{{ board.topology.stamp_match ? '同窗' : '不同窗' }}</strong></div>
        <div><label>切换互斥</label><strong>{{ board.topology.mutex_held ? '占用中' : '空闲' }}<small class="muted"> · {{ board.topology.mutex_key }}</small></strong></div>
      </div>
      <button class="btn" v-if="canDispatch" @click="tryCim">查询拓扑</button>
      <button class="btn ghost" v-if="canDispatch" @click="doTopologySwitch">发起切换（验证空桩）</button>
      <button class="btn ghost" v-if="canDispatch" @click="doTopologyMarkReady">尝试置就绪（空桩必拒）</button>
      <button class="btn ghost" v-if="canDispatch" @click="doTopologyRelease">释放切换互斥</button>
      <p class="err" v-if="stubErr">{{ stubErr }}</p>
    </article>
  </div>
</section>`;
