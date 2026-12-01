// 운영 검토 — 운영자 계정만 쓸 수 있다. 권한은 서버(is_admin)가 정하고, 이 화면은 보여 주기만 한다.
(function () {
  "use strict";
  var body = document.getElementById("adBody");
  var PK = { toilet: "화장실", water: "식수·샘터", shelter: "쉼터", view: "조망", danger: "위험 구간" };
  var ST = { live: "표시 중", hidden: "자동 가림", removed: "제거됨" };
  var filter = "";
  function el(t, c, x) { var e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; }
  function card() { var c = el("div", "me-card"); body.appendChild(c); return c; }
  function ago(iso) { var d = Math.floor((Date.now() - new Date(iso)) / 864e5); return d <= 0 ? "오늘" : d + "일 전"; }
  function pageOf(id) { return /^mt-/.test(id) ? "mountain-" + id.slice(3) + ".html" : "course-" + id + ".html"; }
  function note(msg) { body.innerHTML = ""; var c = card(); c.appendChild(el("p", "me-note", msg)); return c; }
  function rows(r) { return r && !r.error && Array.isArray(r.data) ? r.data : null; }

  function list() {
    Promise.all([CalrankAuth.rpc("admin_poi_list", { p_status: filter || null }), CalrankAuth.rpc("admin_nick_reports")]).then(function (v) {
      var pois = rows(v[0]), reps = rows(v[1]);
      if (!pois) return note("목록을 불러오지 못했습니다. 잠시 뒤 다시 열어 주세요.");
      body.innerHTML = "";
      var f = card(), bar = el("div"); bar.style.cssText = "display:flex;flex-wrap:wrap;gap:8px";
      [["", "전체"], ["live", "표시 중"], ["hidden", "자동 가림"], ["removed", "제거됨"]].forEach(function (o) {
        var b = el("button", "me-btn", o[1]); b.type = "button"; if (filter !== o[0]) { b.style.background = "transparent"; b.style.border = "1px solid currentColor"; b.style.color = "inherit"; }
        b.onclick = function () { filter = o[0]; list(); }; bar.appendChild(b);
      });
      f.appendChild(el("p", "me-note", "장소 제보 " + pois.length + "건" + (pois.length === 200 ? " (최근 200건)" : ""))); f.appendChild(bar);
      var c = card(), ul = el("ul", "me-list"); c.appendChild(ul);
      if (!pois.length) c.appendChild(el("p", "me-note", "해당하는 제보가 없습니다."));
      pois.forEach(function (r) {
        var li = el("li");
        li.appendChild(el("span", "me-tag" + (r.status === "live" ? "" : " no"), ST[r.status] || r.status));
        var a = el("a", "", (PK[r.kind] || r.kind) + " · " + r.route_id + (r.note ? " · " + r.note : "")); a.href = pageOf(r.route_id); a.target = "_blank"; a.rel = "noopener"; li.appendChild(a);
        li.appendChild(el("span", "me-note", (r.nick || "닉네임 없음") + " · 있어요 " + r.yes_u + " / 없어요 " + r.no_u + " · " + ago(r.created_at)));
        var mp = el("a", "", "지도"); mp.href = "https://www.openstreetmap.org/?mlat=" + r.lat + "&mlon=" + r.lon + "#map=18/" + r.lat + "/" + r.lon; mp.target = "_blank"; mp.rel = "noopener"; li.appendChild(mp);
        var nx = r.status === "removed" ? "live" : "removed", b = el("button", "me-btn", nx === "live" ? "복구" : "제거"); b.type = "button"; b.style.marginLeft = "auto";
        b.onclick = function () { b.disabled = true; CalrankAuth.rpc("admin_poi_set", { p_id: r.id, p_status: nx }).then(function (x) { if (x && !x.error && x.data === "ok") list(); else { b.disabled = false; b.textContent = "실패, 다시 시도"; } }); };
        li.appendChild(b); ul.appendChild(li);
      });
      var n = card(); n.appendChild(el("p", "me-note", "닉네임 신고 (서로 다른 신고자 3명 이상이면 지점에서 닉네임이 가려집니다)"));
      var nl = el("ul", "me-list"); n.appendChild(nl);
      if (!reps || !reps.length) n.appendChild(el("p", "me-note", "신고가 없습니다."));
      (reps || []).forEach(function (r) { var li = el("li"); li.appendChild(el("span", "me-tag" + (r.reporters >= 3 ? " no" : ""), r.reporters + "명")); li.appendChild(el("span", "", r.nick || "닉네임 없음")); li.appendChild(el("span", "me-date", ago(r.last_at))); nl.appendChild(li); });
    });
  }

  // 탭: 검토(장소 제보·닉네임 신고) / 현황 / 기록. 기록·현황은 DB 함수(admin_logs_v1.sql)가 있어야 보인다.
  var tabs = null, cur = "review";
  var STEP = [["gq-calc", "등급표 계산"], ["gq-save", "등급표 저장"], ["gu-view", "기어 참여 카드 노출"], ["gu-login", "기어 참여 로그인 단계"], ["gu-submit", "기어 참여 제출"], ["aff-view", "제휴 배너 노출"], ["aff-click", "제휴 링크 클릭"]];
  var KIND = { access_ok: "접근 성공", access_denied: "접근 거부", action: "조치" };
  function fmt(iso) { var d = new Date(iso); return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2) + " " + ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2); }
  function showTab(k) { cur = k; paintTabs(); if (k === "overview") overview(); else if (k === "logs") logs(); else list(); }
  function paintTabs() {
    if (!tabs) { tabs = el("div"); tabs.style.cssText = "display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px"; body.parentNode.insertBefore(tabs, body); }
    tabs.innerHTML = "";
    [["review", "검토"], ["overview", "현황"], ["logs", "기록"]].forEach(function (o) {
      var b = el("button", "me-btn", o[1]); b.type = "button";
      if (cur !== o[0]) { b.style.background = "transparent"; b.style.border = "1px solid currentColor"; b.style.color = "inherit"; }
      b.onclick = function () { showTab(o[0]); }; tabs.appendChild(b);
    });
  }
  function overview() {
    CalrankAuth.rpc("admin_overview").then(function (r) {
      if (!r || r.error || !r.data) return note("현황을 불러오지 못했습니다. (관리자 기록용 DB 함수가 아직 적용되지 않았을 수 있습니다.)");
      var d = r.data; body.innerHTML = "";
      var c = card(); c.appendChild(el("p", "me-note", "최근 7일 단계 이벤트"));
      var ul = el("ul", "me-list"); c.appendChild(ul);
      STEP.forEach(function (s) { var li = el("li"); li.appendChild(el("span", "", s[1])); li.appendChild(el("span", "me-note", String((d.steps7d || {})[s[0]] || 0) + "회")); ul.appendChild(li); });
      var c2 = card(); c2.appendChild(el("p", "me-note", "운영 상태"));
      var u2 = el("ul", "me-list"); c2.appendChild(u2);
      [["진행 중 실험", d.experiments_active + "개"],
       ["제휴 상품 데이터", d.affiliate_rows + "건" + (d.affiliate_last ? " · 마지막 갱신 " + ago(d.affiliate_last) : " (쿠팡 파트너스 승인·키 등록 전)")],
       ["관리자 화면 접근 거부", "오늘 " + d.denied_today + "건 · 7일 " + d.denied_7d + "건"]].forEach(function (x) {
        var li = el("li"); li.appendChild(el("span", "", x[0])); li.appendChild(el("span", "me-note", x[1])); u2.appendChild(li); });
    });
  }
  function logs() {
    CalrankAuth.rpc("admin_audit_list", { p_limit: 200 }).then(function (r) {
      var rs = rows(r); if (!rs) return note("기록을 불러오지 못했습니다. (관리자 기록용 DB 함수가 아직 적용되지 않았을 수 있습니다.)");
      body.innerHTML = ""; var c = card();
      c.appendChild(el("p", "me-note", "관리자 화면 접근과 조치 기록 (최근 " + rs.length + "건)"));
      var ul = el("ul", "me-list"); c.appendChild(ul);
      if (!rs.length) c.appendChild(el("p", "me-note", "기록이 없습니다."));
      rs.forEach(function (x) {
        var li = el("li"); li.appendChild(el("span", "me-tag" + (x.kind === "access_denied" ? " no" : ""), KIND[x.kind] || x.kind));
        li.appendChild(el("span", "", (x.action || "") + (x.target ? " · " + x.target : "")));
        li.appendChild(el("span", "me-note", x.who + " · " + fmt(x.at))); ul.appendChild(li);
      });
    });
  }

  function enter(ok) {
    if (ok) { showTab(cur); return; }
    var c = note("관리자 계정으로 로그인해 주세요."); var b = el("button", "me-btn", "로그인"); b.type = "button"; b.style.marginTop = "14px"; b.onclick = function () { CalrankAuth.openSheet(); }; c.appendChild(b);
  }
  function start() {
    // 화면을 연 것 자체를 기록한다(로그인 전이어도). DB 함수가 아직 없으면 예전 방식(is_admin)으로 판단한다.
    CalrankAuth.rpc("admin_enter").then(function (r) {
      if (r && !r.error && typeof r.data === "boolean") return enter(r.data);
      if (!CalrankAuth.user()) return enter(false);
      CalrankAuth.rpc("is_admin").then(function (x) { if (x && !x.error && x.data === true) { showTab("review"); } else note("운영자 권한이 없는 계정입니다."); });
    });
  }
  var t = 0, w = setInterval(function () { if (window.CalrankAuth || ++t > 50) { clearInterval(w); if (window.CalrankAuth) start(); else body.textContent = "불러오지 못했습니다. 새로고침해 주세요."; } }, 100);
  var last = 0;
  window.addEventListener("calrank:auth", function () { var n = Date.now(); if (n - last < 1500) return; last = n; setTimeout(start, 100); });
})();
