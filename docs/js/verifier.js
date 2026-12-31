/**
 * Shared Quantitative Formulas & 3-Second Announcement Verifier Engine (JS Mirror of engine/models.py)
 * Keeps Python backend & iPhone live stress-testing 100% mathematically identical.
 */

export const TERMINAL_LOAN_RATE = 1.60;
export const TAX_RATE = 0.25;
export const DEFAULT_LOCKUP = 0.483;

export function calcCas33Pct(pb) {
  if (!pb || pb <= 0) return null;
  return Number((((1 - pb) / pb) * 100).toFixed(1));
}

export function calcDebtBuybackImpact(pb, pe, dyPct, frac = 0.05, loanRatePct = TERMINAL_LOAN_RATE) {
  if (frac <= 0 || frac >= 0.95) {
    return { deltaBvps: null, deltaEpsPre: null, deltaEpsPost: null, spreadBp: null, deltaRoeBp: null };
  }
  const rPre = loanRatePct / 100;
  const rPost = rPre * (1 - TAX_RATE);

  const deltaBvps = pb && pb > 0 ? Number(((frac * (1 - pb) / (1 - frac)) * 100).toFixed(2)) : null;
  const deltaEpsPre = pe && pe > 0 ? Number(((frac * (1 - pe * rPre) / (1 - frac)) * 100).toFixed(2)) : null;
  const deltaEpsPost = pe && pe > 0 ? Number(((frac * (1 - pe * rPost) / (1 - frac)) * 100).toFixed(2)) : null;
  const spreadBp = dyPct != null ? Math.round((dyPct - loanRatePct) * 100) : null;

  let deltaRoeBp = null;
  if (pb && pb > 0 && pe && pe > 0) {
    const roe0 = pb / pe;
    const denom = 1 - frac * pb;
    if (denom > 0.05) {
      const roe1 = (roe0 - frac * pb * rPre) / denom;
      deltaRoeBp = Math.round((roe1 - roe0) * 10000);
    }
  }
  return { deltaBvps, deltaEpsPre, deltaEpsPost, spreadBp, deltaRoeBp };
}

export function calcFreeFloatSupportPct(minAmtYi, totalMcapYi, lockup = DEFAULT_LOCKUP) {
  if (!minAmtYi || minAmtYi <= 0 || !totalMcapYi || totalMcapYi <= 0) return null;
  const lr = lockup >= 0 && lockup < 0.95 ? lockup : DEFAULT_LOCKUP;
  const trueFloat = totalMcapYi * (1 - lr);
  if (trueFloat <= 0) return null;
  return Number(((minAmtYi / trueFloat) * 100).toFixed(2));
}

export function calcFcfCoverX(midFcfYi, annualDivYi, loanPrincipalYi) {
  if (midFcfYi == null || !loanPrincipalYi || loanPrincipalYi <= 0) return null;
  return Number(((3 * (midFcfYi - (annualDivYi || 0))) / loanPrincipalYi).toFixed(2));
}

/**
 * Parse raw Chinese exchange announcement text in <1ms on iPhone.
 */
export function parseAnnouncementText(text) {
  const t = (text || '').trim();
  if (!t) return null;

  const isForfeitedCancel = /(限制性股票.*回购注销|回购注销.*限制性股票|股权激励.*回购注销)/.test(t);
  const hasCancel = /(全部注销|予以注销|减少注册资本|注销并减少|注销已回购|依法注销)/.test(t);
  const hasIncentive = !isForfeitedCancel && /(用于员工持股|用于股权激励|员工持股计划|股权激励计划|实施股权激励)/.test(t);
  const hasCbOrStab = /(可转债|转换公司债券|维护公司价值及股东权益|护盘)/.test(t);

  let purpose = 'convert_or_stabilize';
  if (hasCancel && !hasIncentive) purpose = 'cancel';
  else if (hasIncentive) purpose = 'incentive';
  else if (hasCbOrStab) purpose = 'convert_or_stabilize';

  const hasPlacement = /(向特定对象发行|非公开发行|定增|配股)/.test(t);
  const hasCbIssue = /(发行可转债|可转换公司债券|转债转股)/.test(t);
  const hasChangePurpose = /(变更回购股份用途|更改回购用途)/.test(t);

  const hasFormalLoan = /(借款合同|专项贷款合同|授信协议|专户划款|已放款|提款|回购专用证券账户)/.test(t);
  const hasCommitLetter = /(贷款承诺函|贷款意向|授信承诺函|专项贷款承诺)/.test(t);

  let stage = 2;
  if (/(注销实施完成|完成注销|已办理完毕.*注销|通知债权人)/.test(t)) stage = 6;
  else if (/(实施结果|回购完成|增持完成|实施完毕)/.test(t)) stage = 5;
  else if (/(首次回购|首次增持|回购进展|增持进展|比例达到|已累计回购|已累计增持)/.test(t)) stage = 4;
  else if (hasFormalLoan) stage = 3;
  else if (/(回购股份方案|回购预案|增持计划|贷款承诺函|董事会.*回购)/.test(t)) stage = 2;
  else if (/(提议回购|估值提升计划|市值管理制度|倡议)/.test(t)) stage = 1;

  // Amount range extraction
  let minYi = null;
  let maxYi = null;
  const rangeYi = t.match(/(?:不低于|拟(?:回购|增持)[^0-9]{0,12})?(\d+(?:\.\d+)?)\s*(?:亿元)?\s*(?:至|~|-|—|–|到)\s*(\d+(?:\.\d+)?)\s*亿元/);
  if (rangeYi) {
    const a = parseFloat(rangeYi[1]);
    const b = parseFloat(rangeYi[2]);
    minYi = Math.min(a, b);
    maxYi = Math.max(a, b);
  } else {
    const lowYi = t.match(/不低于(?:人民币)?\s*(\d+(?:\.\d+)?)\s*亿元/);
    const highYi = t.match(/不超过(?:人民币)?\s*(\d+(?:\.\d+)?)\s*亿元/);
    const lowWan = t.match(/不低于(?:人民币)?\s*(\d+(?:\.\d+)?)\s*万元/);
    const highWan = t.match(/不超过(?:人民币)?\s*(\d+(?:\.\d+)?)\s*万元/);
    if (lowYi) minYi = parseFloat(lowYi[1]);
    else if (lowWan) minYi = Number((parseFloat(lowWan[1]) / 10000).toFixed(3));
    if (highYi) maxYi = parseFloat(highYi[1]);
    else if (highWan) maxYi = Number((parseFloat(highWan[1]) / 10000).toFixed(3));
  }

  // Try matching stock code 6 digits
  const codeMatch = t.match(/\b([036]\d{5})\b/);

  const tags = [];
  if (minYi != null) tags.push({ text: `下限 ${minYi}亿${maxYi ? ` / 上限 ${maxYi}亿` : ''}`, tone: 'blue' });
  if (purpose === 'cancel') tags.push({ text: '锁定全注销减资', tone: 'green' });
  else if (purpose === 'incentive') tags.push({ text: '用于员工激励(非注销)', tone: 'red' });
  else tags.push({ text: '未明确全注销', tone: 'amber' });

  if (hasFormalLoan) tags.push({ text: '已签正式借款合同(3级+)', tone: 'green' });
  else if (hasCommitLetter) tags.push({ text: '仅为贷款承诺函(≠已放款)', tone: 'amber' });

  if (hasPlacement) tags.push({ text: '检测到定增/配股稀释信号', tone: 'red' });
  if (hasCbIssue) tags.push({ text: '检测到可转债扩容信号', tone: 'red' });
  if (hasChangePurpose) tags.push({ text: '检测到变更用途警示', tone: 'red' });

  return {
    codeHint: codeMatch ? codeMatch[1] : null,
    minYi,
    maxYi,
    purpose,
    stage,
    dilutionPct: hasPlacement || hasCbIssue ? 3 : 0,
    tags,
  };
}

/**
 * Evaluate complete 3-second verdict card from stock baseline + user/parsed inputs.
 */
export function runThreeSecondVerdict({ stock, minAmtYi, purpose, stage, dilutionPct }) {
  const pb = stock?.pb ?? 0.85;
  const pe = stock?.pe ?? 9.5;
  const dy = stock?.dy_pct ?? 4.2;
  const mcap = stock?.total_mcap_yi ?? 300;
  const lockup = stock?.lockup_ratio ?? DEFAULT_LOCKUP;
  const fcfMid = stock?.is_cyclical ? (stock.cyc_fcf_mid_yi ?? stock.fcf_yi ?? 20) : (stock?.fcf_yi ?? 25);
  const annualDiv = stock?.annual_div_yi ?? Number((mcap * (dy / 100)).toFixed(2));
  const isFirewall = stock?.pool_id === 'firewall';

  const buybackFrac = mcap > 0 && minAmtYi > 0 ? Math.min(0.20, minAmtYi / mcap) : 0.05;
  const cas33 = calcCas33Pct(pb);
  const impact = calcDebtBuybackImpact(pb, pe, dy, buybackFrac);
  const supportPct = calcFreeFloatSupportPct(minAmtYi, mcap, lockup);
  const cancelPct = purpose === 'cancel' ? Number((buybackFrac * 100).toFixed(2)) : 0;
  const esopPct = purpose === 'incentive' ? Number((buybackFrac * 100).toFixed(2)) : 0;
  const netShareChange = Number((dilutionPct + esopPct - cancelPct).toFixed(2));
  const fcfCover = calcFcfCoverX(fcfMid, annualDiv, minAmtYi || mcap * 0.02);

  // Determine overall verdict
  let level = 'green';
  let title = '通过验真 · 高成色真注销信号';
  let summary = '满足国资委实业口径、破净增厚、全注销缩股与自由流通盘筹码支撑，可在实买成本区右侧跟踪。';

  if (isFirewall) {
    level = 'red';
    title = '一票否决 · 管辖/风控防火墙隔离';
    summary = (stock.firewall_reasons || ['属于非国资委实业央企或亏损微盘尾部']).join('；');
  } else if (purpose === 'incentive' || netShareChange >= 0) {
    level = 'red';
    title = '一票否决 · 净稀释 / 伪市值管理';
    summary =
      purpose === 'incentive'
        ? '回购留作员工激励而非注销，实证长期跑输大盘且不缩减总股本，触发净稀释红灯。'
        : `同期定增/转债导致净股本变动率 +${netShareChange}% (≥0%)，前脚回购后脚扩容，无条件否决。`;
  } else if (pb > 1.2) {
    level = 'amber';
    title = '高估警示 · PB>1.2x 回购净摊薄净资产';
    summary = `当前 PB ${pb.toFixed(2)}x 已脱离破净区，继续举债回购将摊薄每股净资产(${impact.deltaBvps}%)，严防追高接盘。`;
  } else if (fcfCover != null && fcfCover < 1.0) {
    level = 'red';
    title = '现金流红灯 · 3年余量FCF不足以还本';
    summary = `跨周期3年分红后余量FCF覆盖率仅 ${fcfCover}x (<1.0x)，谨防“借新债发股息”与周期下行反噬。`;
  } else if (stage <= 2) {
    level = 'amber';
    title = '弱信号观察 · 等待3级正式签约/实买';
    summary = '当前仅处1–2级口头表态或贷款承诺函阶段（全市场签约与放款存在1600亿落差），严禁追高，待正式借款合同或首次实买确认。';
  } else if (supportPct != null && supportPct < 1.5) {
    level = 'amber';
    title = '筹码偏薄 · 拟买下限占真实流通盘不足1.5%';
    summary = `扣除大股东锁仓(${(lockup * 100).toFixed(1)}%)后，下限支撑度仅 ${supportPct}% (<1.5%)，对二级市场供需托底有限。`;
  }

  return {
    level,
    title,
    summary,
    metrics: {
      pb,
      pe,
      dy,
      mcap,
      lockup,
      cas33,
      impact,
      supportPct,
      netShareChange,
      fcfCover,
      buybackPct: Number((buybackFrac * 100).toFixed(2)),
    },
  };
}
