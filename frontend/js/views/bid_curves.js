export const bidCurvesView = `
<section class="view bid-curves" v-if="tab===1">
  <header class="view-head"><h2>申报曲线</h2><p class="muted">机组分段报价与量价叠加</p></header>
  <select v-model.number="selectedPeriod" @change="loadBids"><option v-for="p in periods" :key="p.id" :value="p.id">{{p.period_code}}</option></select>
  <article class="topo-strip" v-if="board && board.topology" :class="board.topology.ready ? 'ok' : 'blocked'">
    <span>拓扑就绪位 <strong :class="board.topology.ready_flag ? 'flag-on' : 'flag-off'">{{ board.topology.ready_flag ? 'True' : 'False' }}</strong></span>
    <span>就绪戳 <code>{{ shortStamp(board.topology.ready_input_stamp) }}</code></span>
    <span>演算输入戳 <code>{{ shortStamp(board.topology.current_input_stamp) }}</code></span>
    <span>同窗 <strong :class="board.topology.stamp_match ? 'flag-on' : 'flag-off'">{{ board.topology.stamp_match ? '是' : '否' }}</strong></span>
    <span class="muted">切换中半成品不得进价区</span>
  </article>
  <div class="bid-grid">
    <article v-for="g in bidGroups" :key="g.unit" class="bid-card">
      <h3>{{ g.unit }} <span class="fuel">{{ g.fuel }}</span></h3>
      <ul class="seg-list">
        <li v-for="s in g.segments" :key="s.segment_no">
          <span class="seg-no">段{{ s.segment_no }}</span>
          <span class="price">{{ s.price_yuan_mwh }} 元/MWh</span>
          <span class="qty">{{ s.quantity_mwh }} MWh</span>
        </li>
      </ul>
      <div class="mini-bar">
        <div v-for="s in g.segments" :key="'b'+s.segment_no" class="bar-fill" :style="{width: barWidth(s.quantity_mwh)+'%'}"></div>
      </div>
    </article>
  </div>
  <form v-if="canTrade" class="bid-form" @submit.prevent="submitBid">
    <h4>追加报价段</h4>
    <p class="hint" v-if="board && board.topology && !board.topology.stamp_match">报价改动会漂移演算输入戳，切换中就绪位将随之失配。</p>
    <input v-model="bidForm.unit_code" placeholder="机组编码"/>
    <input v-model.number="bidForm.segment_no" type="number" min="1"/>
    <input v-model.number="bidForm.price_yuan_mwh" type="number" step="0.01"/>
    <input v-model.number="bidForm.quantity_mwh" type="number" step="0.01"/>
    <button class="btn">提交</button>
  </form>
</section>`;
