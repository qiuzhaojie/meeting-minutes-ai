// 单页应用逻辑：登录鉴权、会议记录管理、纪要报告、人工复核、风险告警与账号管理。
const { createApp } = Vue;

// 登录凭证只保存在当前页面内存中：关闭或刷新页面后自动失效，不写入浏览器本地存储。
// 仅用于清理旧版本可能残留的本地凭证，不再用于恢复登录。
const LEGACY_TOKEN_KEY = "meeting_minutes_token";

createApp({
  data() {
    return {
      loggedIn: false,
      token: "",
      actor: { id: "", name: "", role: "attendee" },
      loginForm: { username: "", password: "" },
      loginError: "",
      view: "meetings",
      meetings: [],
      form: {
        title: "", meeting_type: "", raw_note: "", recorder: "",
        meeting_date: "", location: "", attendees: "",
      },
      editingId: null,
      currentMinute: null,
      degraded: null,
      reviewComment: "",
      knowledge: { name: "", version: "", items: [] },
      kbForm: { category: "公司术语表", title: "", keywords: "", content: "" },
      editingKbId: null,
      kbReport: null,
      kbReportError: "",
      filters: {
        keyword: "", meeting_type: "", meeting_date: "",
        minute_status: "", review_action: "",
      },
      exportFormat: "md",
      stats: null,
      riskAlerts: [],
      riskOpenCount: 0,
      riskNotice: "",
      users: [],
      userForm: { username: "", name: "", role: "attendee", password: "" },
      opLogs: [],
      opLogFilters: { actor_id: "", action: "", result: "" },
      showModal: false,
      showVersionModal: false,
      minuteVersions: [],
      reportVersions: [],
      compareKind: "minute",
      compareLeft: null,
      compareRight: null,
      compareResult: null,
      loading: false,
      toast: "",
      toastTimer: null,
    };
  },

  computed: {
    // 组织者：可管理知识库、统计、账号与风险
    canEdit() {
      return this.loggedIn && this.actor.role === "organizer";
    },
    // 任何已登录账号都可以录入自己的会议记录
    canCreate() {
      return this.loggedIn && !!this.actor.id;
    },
    isCurrentRecorder() {
      const minute = this.currentMinute;
      if (!minute) return false;
      if (minute.recorder_id) return minute.recorder_id === this.actor.id;
      const meeting = this.meetings.find((row) => row.id === minute.meeting_id);
      return !!meeting && meeting.recorder === this.actor.name;
    },
    canReview() {
      const minute = this.currentMinute;
      if (!minute) return false;
      if (typeof minute.can_review === "boolean") return minute.can_review;
      return this.canEdit || this.isCurrentRecorder;
    },
    canSubmitReview() {
      const minute = this.currentMinute;
      if (!minute || !this.isCurrentRecorder) return false;
      return ["draft", "revising", "feedback"].includes(minute.workflow_status || "draft");
    },
    canReviewNow() {
      return this.canReview && this.currentMinute && this.currentMinute.workflow_status === "submitted";
    },
    reviewerLabel() {
      const minute = this.currentMinute;
      if (!minute || !minute.reviewer_role) return "";
      return minute.reviewer_role === "recorder" ? "记录人本人" : "组织者代复核";
    },
    // 组织者复核后反馈给记录人；普通参会人（非记录人）看不到复核结论
    reviewFeedback() {
      const minute = this.currentMinute;
      if (!minute || !minute.review_action) return null;
      if (!this.isCurrentRecorder && !this.canEdit) return null;
      const byOrganizer = minute.reviewer_role === "organizer_proxy";
      const action = minute.review_action;
      let title = "复核已通过";
      if (action === "rejected") title = byOrganizer ? "组织者复核不通过，请修改" : "复核不通过，请修改";
      if (action === "pending") title = byOrganizer ? "组织者要求暂不处理，请确认" : "暂不处理，请确认";
      return {
        action,
        title,
        note: minute.human_note || "",
        reviewer: byOrganizer ? "组织者代复核" : "记录人本人",
        time: minute.reviewed_at || "",
      };
    },
    roleLabel() {
      return this.actor.role === "organizer" ? "组织者" : "参会人";
    },
    meetingTypeOptions() {
      return [...new Set(this.meetings.map((row) => row.meeting_type).filter(Boolean))];
    },
    knowledgeGroups() {
      const groups = [];
      for (const item of this.knowledge.items || []) {
        const category = item.category || "未分类";
        let group = groups.find((row) => row.category === category);
        if (!group) {
          group = { category, items: [] };
          groups.push(group);
        }
        group.items.push(item);
      }
      return groups;
    },
  },

  mounted() {
    // 每次打开页面都回到登录页；同时清掉旧版本写入的本地"通行卡"。
    localStorage.removeItem(LEGACY_TOKEN_KEY);
    this.loggedIn = false;
  },

  methods: {
    // ---------- 鉴权与通用请求 ----------
    async request(path, options = {}) {
      const headers = { ...(options.headers || {}) };
      if (this.token) headers["Authorization"] = "Bearer " + this.token;
      if (options.body) headers["Content-Type"] = "application/json";
      const response = await fetch("/api" + path, { ...options, headers });
      const text = await response.text();
      let data = null;
      if (text) {
        try {
          data = JSON.parse(text);
        } catch (error) {
          data = text;
        }
      }
      if (!response.ok) {
        const detail = data && data.detail ? data.detail : data;
        const message = detail ? String(detail) : "请求失败：" + response.status;
        if (response.status === 401) {
          this.clearSession();
          this.loginError = "登录已失效，请重新登录";
        } else if (response.status === 403) {
          this.riskNotice = message;
        }
        throw new Error(message);
      }
      return data;
    },

    async requestBlob(path) {
      const response = await fetch("/api" + path, {
        headers: { Authorization: "Bearer " + this.token },
      });
      if (!response.ok) {
        const text = await response.text();
        if (response.status === 401) this.clearSession();
        if (response.status === 403) this.riskNotice = text || "越权访问已被拒绝";
        throw new Error(text || "下载失败：" + response.status);
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = disposition.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : "download";
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    },

    async login() {
      if (!this.loginForm.username.trim() || !this.loginForm.password) {
        this.loginError = "请输入用户名和密码";
        return;
      }
      this.loading = true;
      this.loginError = "";
      try {
        const response = await fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: this.loginForm.username.trim(),
            password: this.loginForm.password,
          }),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || "登录失败");
        // 凭证仅存内存，不写入 localStorage / sessionStorage
        this.token = data.token;
        this.actor = data.user;
        this.loggedIn = true;
        this.form.recorder = data.user.name;
        this.loginForm.password = "";
        this.view = "meetings";
        await Promise.all([
          this.loadMeetings(),
          this.loadKnowledge(),
          this.loadRiskCount(),
        ]);
        this.notify("登录成功，当前身份：" + this.actor.name);
      } catch (error) {
        this.loginError = error.message;
      } finally {
        this.loading = false;
      }
    },

    async logout() {
      try {
        await this.request("/auth/logout", { method: "POST" });
      } catch (error) {
        // 退出时即使 Token 失效也清理本地状态
      }
      this.clearSession();
      this.notify("已退出登录");
    },

    clearSession() {
      this.token = "";
      this.loggedIn = false;
      this.actor = { id: "", name: "", role: "attendee" };
      this.view = "meetings";
      this.meetings = [];
      this.currentMinute = null;
      this.degraded = null;
      this.kbReport = null;
      this.stats = null;
      this.riskAlerts = [];
      this.riskOpenCount = 0;
      this.riskNotice = "";
      this.users = [];
      this.opLogs = [];
      this.opLogFilters = { actor_id: "", action: "", result: "" };
      this.showModal = false;
      this.showVersionModal = false;
    },

    canModify(meeting) {
      if (!meeting || !this.loggedIn) return false;
      if (meeting.recorder_id) return meeting.recorder_id === this.actor.id;
      return !!meeting.recorder && meeting.recorder === this.actor.name;
    },

    goEditFromReview() {
      if (!this.currentMinute) return;
      const meeting = this.meetings.find((row) => row.id === this.currentMinute.meeting_id);
      if (!meeting || !this.canModify(meeting)) {
        this.notify("只有记录人本人可以修改该会议记录");
        return;
      }
      this.editMeeting(meeting);
      this.notify("请根据复核意见修改原始记录，保存后重新生成纪要");
    },

    notify(message) {
      this.toast = String(message || "");
      if (this.toastTimer) clearTimeout(this.toastTimer);
      this.toastTimer = setTimeout(() => {
        this.toast = "";
      }, 2800);
    },

    short(text, length) {
      const value = String(text || "");
      if (!value) return "—";
      return value.length > length ? value.slice(0, length) + "…" : value;
    },

    formatTime(value) {
      if (!value) return "—";
      return String(value).replace("T", " ");
    },

    statusClass(status) {
      if (status === "已生成") return "generated";
      if (status === "分析失败待人工处理") return "failed";
      return "";
    },

    sectionLabel(name) {
      const labels = {
        topics: "议题",
        decisions: "决议",
        action_items: "待办",
        risks: "风险",
        per_item_results: "逐项结论",
        items: "知识库条目",
      };
      return labels[name] || name;
    },

    reviewLabel(action) {
      if (action === "adopted") return "已采纳";
      if (action === "rejected") return "不采纳";
      if (action === "pending") return "暂不处理";
      return "未复核";
    },

    reviewClass(action) {
      return action || "";
    },

    workflowLabel(status) {
      const labels = {
        draft: "草稿", submitted: "待复核", feedback: "已反馈待修改",
        revising: "修订中", archived: "已归档",
      };
      return labels[status || "draft"] || "草稿";
    },

    workflowClass(status) {
      const map = {
        draft: "draft", submitted: "submitted", feedback: "feedback",
        revising: "revising", archived: "archived",
      };
      return map[status || "draft"] || "draft";
    },

    todoLabel(status) {
      const labels = {
        pending: "待确认", in_progress: "进行中", done: "已完成", overdue: "已逾期",
      };
      return labels[status || "pending"] || "待确认";
    },

    todoClass(status) {
      return status || "pending";
    },

    // ---------- 会议记录 ----------
    async loadMeetings() {
      try {
        const query = new URLSearchParams();
        for (const [key, value] of Object.entries(this.filters)) {
          if (value) query.append(key, value);
        }
        const suffix = query.toString() ? "?" + query.toString() : "";
        this.meetings = await this.request("/meetings" + suffix);
      } catch (error) {
        this.notify(error.message);
      }
    },

    async resetFilters() {
      this.filters = {
        keyword: "", meeting_type: "", meeting_date: "",
        minute_status: "", review_action: "",
      };
      await this.loadMeetings();
    },

    async exportMinute() {
      if (!this.currentMinute) return;
      try {
        await this.requestBlob("/minutes/" + this.currentMinute.id + "/export?format=" + this.exportFormat);
        this.notify("纪要已导出");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async exportKbReport() {
      if (!this.kbReport) {
        this.notify("请先生成对照报告");
        return;
      }
      try {
        await this.requestBlob("/kb-reports/" + this.kbReport.id + "/export?format=" + this.exportFormat);
        this.notify("对照报告已导出");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async loadStats() {
      try {
        this.stats = await this.request("/stats");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async openVersionModal() {
      if (!this.currentMinute) return;
      this.showVersionModal = true;
      this.compareKind = "minute";
      this.compareLeft = null;
      this.compareRight = null;
      this.compareResult = null;
      await this.loadVersions();
    },

    async loadVersions() {
      try {
        this.minuteVersions = await this.request(
          "/meetings/" + this.currentMinute.meeting_id + "/minute-versions"
        );
        this.reportVersions = await this.request(
          "/minutes/" + this.currentMinute.id + "/kb-report-versions"
        );
      } catch (error) {
        this.notify(error.message);
      }
    },

    switchCompareKind(kind) {
      this.compareKind = kind;
      this.compareLeft = null;
      this.compareRight = null;
      this.compareResult = null;
    },

    selectVersion(id, slot) {
      if (slot === "left") {
        this.compareLeft = id;
        if (this.compareRight === id) this.compareRight = null;
      } else {
        this.compareRight = id;
        if (this.compareLeft === id) this.compareLeft = null;
      }
      this.compareResult = null;
    },

    async compareVersions() {
      if (!this.compareLeft || !this.compareRight) {
        this.notify("请先选择两个不同版本");
        return;
      }
      const path = this.compareKind === "minute"
        ? "/minutes/" + this.compareLeft + "/compare?with_id=" + this.compareRight
        : "/kb-reports/" + this.compareLeft + "/compare?with_id=" + this.compareRight;
      try {
        this.compareResult = await this.request(path);
      } catch (error) {
        this.notify(error.message);
      }
    },

    // ---------- 知识库 ----------
    isForcedItem(item) {
      return item.category === "通用判定口径" || String(item.title || "").startsWith("通用");
    },

    async loadKnowledge() {
      try {
        this.knowledge = await this.request("/knowledge");
      } catch (error) {
        this.notify(error.message);
      }
    },

    resetKbForm() {
      this.kbForm = { category: "公司术语表", title: "", keywords: "", content: "" };
      this.editingKbId = null;
    },

    editKnowledgeItem(item) {
      this.editingKbId = item.id;
      this.kbForm = {
        category: item.category || "",
        title: item.title || "",
        keywords: (item.keywords || []).join("、"),
        content: item.content || "",
      };
      this.view = "knowledge";
    },

    async saveKnowledgeItem() {
      if (!this.kbForm.category.trim() || !this.kbForm.title.trim() || !this.kbForm.content.trim()) {
        this.notify("分类、名称与内容不能为空");
        return;
      }
      const payload = {
        category: this.kbForm.category.trim(),
        title: this.kbForm.title.trim(),
        keywords: this.kbForm.keywords,
        content: this.kbForm.content.trim(),
      };
      this.loading = true;
      try {
        if (this.editingKbId) {
          await this.request("/knowledge/" + this.editingKbId, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
        } else {
          await this.request("/knowledge", {
            method: "POST",
            body: JSON.stringify(payload),
          });
        }
        this.resetKbForm();
        await this.loadKnowledge();
        this.notify("知识库条目已保存，后续生成将按新条目对照");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async removeKnowledgeItem(item) {
      if (this.isForcedItem(item)) {
        this.notify("通用判定口径条目为强制引用项，不可删除");
        return;
      }
      if (!window.confirm("确认删除知识库条目“" + item.title + "”？")) return;
      this.loading = true;
      try {
        await this.request("/knowledge/" + item.id, { method: "DELETE" });
        if (this.editingKbId === item.id) this.resetKbForm();
        await this.loadKnowledge();
        this.notify("知识库条目已删除");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async loadKbReport(minuteId) {
      try {
        this.kbReport = await this.request("/minutes/" + minuteId + "/kb-report");
        this.kbReportError = "";
      } catch (error) {
        this.kbReport = null;
        this.kbReportError = error.message;
      }
    },

    async generateKbReport() {
      if (!this.currentMinute) return;
      this.loading = true;
      this.kbReportError = "";
      try {
        const result = await this.request("/minutes/" + this.currentMinute.id + "/kb-report", {
          method: "POST",
        });
        if (result.degraded) {
          this.kbReport = null;
          this.kbReportError = result.reason || "分析失败，待人工处理";
          this.notify("对照报告分析失败，已记录降级运行");
        } else {
          this.kbReport = result;
          this.notify(result.mode === "test" ? "对照报告已生成（测试模式）" : "对照报告已生成");
        }
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    resetForm() {
      this.form = {
        title: "",
        meeting_type: "",
        raw_note: "",
        recorder: this.actor.name,
        meeting_date: "",
        location: "",
        attendees: "",
      };
      this.editingId = null;
    },

    editMeeting(meeting) {
      this.editingId = meeting.id;
      this.form = {
        title: meeting.title || "",
        meeting_type: meeting.meeting_type || "",
        raw_note: meeting.raw_note || "",
        recorder: meeting.recorder || "",
        meeting_date: meeting.meeting_date || "",
        location: meeting.location || "",
        attendees: meeting.attendees || "",
      };
      this.view = "meetings";
    },

    async saveMeeting() {
      if (!this.form.title.trim() || !this.form.raw_note.trim()) {
        this.notify("会议主题与原始记录不能为空");
        return;
      }
      const payload = {
        title: this.form.title.trim(),
        meeting_type: this.form.meeting_type.trim(),
        raw_note: this.form.raw_note,
        recorder: this.form.recorder.trim() || this.actor.name,
        meeting_date: this.form.meeting_date.trim(),
        location: this.form.location.trim(),
        attendees: this.form.attendees.trim(),
      };
      this.loading = true;
      try {
        if (this.editingId) {
          await this.request("/meetings/" + this.editingId, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
        } else {
          await this.request("/meetings", {
            method: "POST",
            body: JSON.stringify(payload),
          });
        }
        this.resetForm();
        await this.loadMeetings();
        this.notify("会议记录已保存");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async removeMeeting(meeting) {
      if (!window.confirm("确认删除会议记录“" + meeting.title + "”？相关纪要也会一并删除。")) return;
      this.loading = true;
      try {
        await this.request("/meetings/" + meeting.id, { method: "DELETE" });
        if (this.editingId === meeting.id) this.resetForm();
        if (this.currentMinute && this.currentMinute.meeting_id === meeting.id) {
          this.currentMinute = null;
          this.kbReport = null;
          this.kbReportError = "";
        }
        await this.loadMeetings();
        this.notify("会议记录已删除");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async generate(meeting) {
      this.loading = true;
      this.view = "report";
      this.currentMinute = null;
      this.degraded = null;
      this.reviewComment = "";
      this.kbReport = null;
      this.kbReportError = "";
      this.showVersionModal = false;
      try {
        const result = await this.request("/meetings/" + meeting.id + "/generate", {
          method: "POST",
        });
        if (result.degraded) {
          this.degraded = {
            meeting: meeting,
            reason: result.reason,
            mode: result.mode,
          };
          this.notify("分析失败，已记录降级运行");
        } else {
          this.currentMinute = result.minute;
          this.reviewComment = result.minute.human_note || "";
          this.loadKbReport(result.minute.id);
          this.notify(result.mode === "test" ? "已生成纪要（测试模式）" : "已生成纪要");
        }
        await this.loadMeetings();
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async openMinute(minuteId) {
      if (!minuteId) return;
      this.loading = true;
      try {
        const minute = await this.request("/minutes/" + minuteId);
        this.currentMinute = minute;
        this.degraded = null;
        this.reviewComment = minute.human_note || "";
        this.kbReport = null;
        this.kbReportError = "";
        this.showModal = false;
        this.showVersionModal = false;
        this.view = "report";
        this.loadKbReport(minute.id);
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async submitReview(action) {
      if (!this.currentMinute) return;
      this.loading = true;
      try {
        const updated = await this.request("/minutes/" + this.currentMinute.id + "/review", {
          method: "POST",
          body: JSON.stringify({ action: action, comment: this.reviewComment }),
        });
        this.currentMinute = updated;
        this.reviewComment = updated.human_note || "";
        await this.loadMeetings();
        this.notify("人工复核结果已保存");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async submitMinute() {
      if (!this.currentMinute) return;
      this.loading = true;
      try {
        const updated = await this.request(
          "/minutes/" + this.currentMinute.id + "/submit", { method: "POST" }
        );
        this.currentMinute = updated;
        await this.loadMeetings();
        this.notify("已提交复核，等待组织者处理");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async updateTodoStatus(item, status) {
      if (!this.currentMinute || !item || !item.id) return;
      this.loading = true;
      try {
        const updated = await this.request(
          "/minutes/" + this.currentMinute.id + "/todos/" + encodeURIComponent(item.id),
          { method: "PUT", body: JSON.stringify({ status: status }) }
        );
        this.currentMinute = updated;
        await this.loadMeetings();
        this.notify("待办状态已更新");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    // ---------- 操作审计日志 ----------
    async loadOpLogs() {
      if (!this.canEdit) return;
      try {
        const query = new URLSearchParams();
        for (const [key, value] of Object.entries(this.opLogFilters)) {
          if (value) query.append(key, value);
        }
        const suffix = query.toString() ? "?" + query.toString() : "";
        this.opLogs = await this.request("/op-logs" + suffix);
      } catch (error) {
        this.notify(error.message);
      }
    },

    // ---------- 风险警报 ----------
    async loadRiskCount() {
      if (!this.canEdit) return;
      try {
        const data = await this.request("/risks?limit=1");
        this.riskOpenCount = data.open_count;
      } catch (error) {
        // 风险数量加载失败不影响主流程
      }
    },

    async loadRisks() {
      if (!this.canEdit) return;
      try {
        const data = await this.request("/risks");
        this.riskAlerts = data.items;
        this.riskOpenCount = data.open_count;
      } catch (error) {
        this.notify(error.message);
      }
    },

    async resolveRisk(alert) {
      try {
        await this.request("/risks/" + alert.id + "/resolve", { method: "POST" });
        await this.loadRisks();
        this.notify("风险已标记为已处理");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async deleteRisk(alert) {
      if (!window.confirm("确认删除该风险告警？")) return;
      try {
        await this.request("/risks/" + alert.id, { method: "DELETE" });
        await this.loadRisks();
        this.notify("风险告警已删除");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async clearRisks() {
      if (!window.confirm("确认清空已处理的风险告警？未处理记录不会被删除。")) return;
      try {
        const data = await this.request("/risks?resolved_only=true", { method: "DELETE" });
        await this.loadRisks();
        this.notify("已清理 " + data.deleted + " 条已处理风险");
      } catch (error) {
        this.notify(error.message);
      }
    },

    // ---------- 账号管理 ----------
    async loadUsers() {
      if (!this.canEdit) return;
      try {
        this.users = await this.request("/users");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async createUser() {
      if (!this.userForm.username.trim() || this.userForm.password.length < 6) {
        this.notify("请填写用户名与至少 6 位密码");
        return;
      }
      this.loading = true;
      try {
        await this.request("/users", {
          method: "POST",
          body: JSON.stringify({
            username: this.userForm.username.trim(),
            name: this.userForm.name.trim(),
            role: this.userForm.role,
            password: this.userForm.password,
          }),
        });
        this.userForm = { username: "", name: "", role: "attendee", password: "" };
        await this.loadUsers();
        this.notify("账号已创建");
      } catch (error) {
        this.notify(error.message);
      } finally {
        this.loading = false;
      }
    },

    async toggleUser(user) {
      try {
        await this.request("/users/" + user.id + "/active?active=" + (!user.is_active), {
          method: "PUT",
        });
        await this.loadUsers();
        this.notify(user.is_active ? "账号已停用" : "账号已启用");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async resetUserPassword(user) {
      const password = window.prompt("为 " + user.name + " 设置新密码（至少 6 位）：", "");
      if (!password || password.length < 6) {
        this.notify("密码至少需要 6 位");
        return;
      }
      try {
        await this.request("/users/" + user.id + "/reset-password", {
          method: "POST",
          body: JSON.stringify({ password: password }),
        });
        this.notify("密码已重置，该账号旧会话已失效");
      } catch (error) {
        this.notify(error.message);
      }
    },

    async removeUser(user) {
      if (!window.confirm("确认删除账号“" + user.username + "”？其历史业务数据会保留。")) return;
      try {
        await this.request("/users/" + user.id, { method: "DELETE" });
        await this.loadUsers();
        this.notify("账号已删除");
      } catch (error) {
        this.notify(error.message);
      }
    },
  },
}).mount("#app");
