import {
  Alert,
  App as AntdApp,
  Avatar,
  Button,
  Card,
  Col,
  Empty,
  Form,
  Input,
  Modal,
  Popconfirm,
  Row,
  Segmented,
  Space,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from "antd";
import {
  CameraOutlined,
  CopyOutlined,
  DeleteOutlined,
  KeyOutlined,
  PlusOutlined,
  ReloadOutlined,
  RobotOutlined,
  SettingOutlined,
  StopOutlined,
} from "@ant-design/icons";
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { mcpTokens, users } from "@/api/client";
import type { MCPTokenCreated } from "@/api/types";
import { extractError, http } from "@/api/http";
import { useAuthStore } from "@/store/auth";
import { useUIStore, ACCENT_PRESETS, AccentName } from "@/store/ui";
import ChangePasswordModal from "@/components/modals/ChangePasswordModal";
import { formatDate, initials } from "@/utils/format";

// Avatar caps - keep in sync with the backend AVATAR_MAX_BYTES /
// AVATAR_ALLOWED_MIMES values in app/api/routes/users.py.
const AVATAR_MAX_BYTES = 5 * 1024 * 1024;
const AVATAR_ALLOWED_MIMES = new Set([
  "image/png",
  "image/jpeg",
  "image/jpg",
  "image/gif",
  "image/webp",
]);

export default function SettingsPage() {
  const { user, setUser } = useAuthStore();
  const { mode, setMode, accent, setAccent } = useUIStore();
  const { message, modal } = AntdApp.useApp();
  const qc = useQueryClient();
  const [pwOpen, setPwOpen] = useState(false);
  const [avatarPreview, setAvatarPreview] = useState<string | null>(null);
  const [avatarUploading, setAvatarUploading] = useState(false);
  const [form] = Form.useForm();

  // Refresh the local avatar blob whenever the user's avatar URL changes
  // (login, upload, delete). We deliberately fetch through axios so the JWT
  // is sent - browsers won't add Authorization to a plain <img src>.
  useEffect(() => {
    if (!user?.avatar) {
      setAvatarPreview(null);
      return;
    }
    let cancelled = false;
    let createdUrl: string | null = null;
    const path = user.avatar.startsWith("/api/") ? user.avatar.slice(4) : user.avatar;
    http
      .get<Blob>(path, { responseType: "blob" })
      .then((r) => {
        if (cancelled) return;
        createdUrl = URL.createObjectURL(r.data);
        setAvatarPreview(createdUrl);
      })
      .catch(() => {
        if (!cancelled) setAvatarPreview(null);
      });
    return () => {
      cancelled = true;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [user?.avatar]);

  const submit = async () => {
    if (!user) return;
    try {
      const v = await form.validateFields();
      const updated = await users.update(user.id, v);
      setUser(updated);
      message.success("已保存");
    } catch (e) {
      if ((e as { errorFields?: unknown }).errorFields) return;
      message.error(extractError(e, "保存失败"));
    }
  };

  const validateAvatarFile = (file: File): string | null => {
    if (!AVATAR_ALLOWED_MIMES.has(file.type)) {
      return "仅支持 PNG / JPEG / GIF / WebP 格式";
    }
    if (file.size > AVATAR_MAX_BYTES) {
      return `文件过大（最大 ${AVATAR_MAX_BYTES / (1024 * 1024)} MB）`;
    }
    return null;
  };

  const handleAvatarUpload = async (file: File) => {
    const err = validateAvatarFile(file);
    if (err) {
      message.error(err);
      return;
    }
    setAvatarUploading(true);
    try {
      const updated = await users.uploadAvatar(file);
      setUser(updated);
      // Force any cached <UserBadge> instances to re-fetch (their blob cache
      // is keyed by the URL and the URL stays the same for me, but other
      // users will have their badges pulled via this query key).
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["users-light"] });
      message.success("头像已更新");
    } catch (e) {
      message.error(extractError(e, "头像上传失败"));
    } finally {
      setAvatarUploading(false);
    }
  };

  const handleAvatarDelete = () => {
    if (!user?.avatar) return;
    modal.confirm({
      title: "移除头像？",
      content: "移除后将显示姓名首字母作为占位。",
      okText: "移除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await users.removeAvatar();
          setUser({ ...user, avatar: null });
          qc.invalidateQueries({ queryKey: ["users"] });
          qc.invalidateQueries({ queryKey: ["users-light"] });
          message.success("头像已移除");
        } catch (e) {
          message.error(extractError(e, "操作失败"));
        }
      },
    });
  };

  if (!user) return null;

  return (
    <div className="slf-page">
      <h1 className="slf-page-title">
        <SettingOutlined /> 个人设置
      </h1>

      <Row gutter={[16, 16]}>
        <Col xs={24} md={14}>
          <Card title="基础信息" bordered={false}>
            <div
              style={{
                display: "flex",
                gap: 20,
                alignItems: "center",
                marginBottom: 24,
                padding: "12px 0",
              }}
            >
              <div style={{ position: "relative" }}>
                <Avatar
                  size={88}
                  src={avatarPreview || undefined}
                  style={{
                    background: avatarPreview
                      ? undefined
                      : "linear-gradient(135deg, var(--accent), #722ed1)",
                    color: "white",
                    fontSize: 28,
                    fontWeight: 700,
                  }}
                >
                  {avatarPreview ? null : initials(user.full_name || user.username)}
                </Avatar>
                <Upload
                  accept={Array.from(AVATAR_ALLOWED_MIMES).join(",")}
                  showUploadList={false}
                  beforeUpload={(file) => {
                    handleAvatarUpload(file as File);
                    return false; // suppress AntD's default upload pipeline
                  }}
                >
                  <Tooltip title="更换头像">
                    <Button
                      shape="circle"
                      size="small"
                      type="primary"
                      icon={<CameraOutlined />}
                      loading={avatarUploading}
                      style={{
                        position: "absolute",
                        right: -2,
                        bottom: -2,
                        boxShadow: "0 2px 8px rgba(0,0,0,0.2)",
                      }}
                    />
                  </Tooltip>
                </Upload>
              </div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 16, fontWeight: 600 }}>
                  {user.full_name || user.username}
                </div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  PNG / JPEG / GIF / WebP，单文件 ≤ {AVATAR_MAX_BYTES / (1024 * 1024)} MB
                </Typography.Text>
                <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
                  <Upload
                    accept={Array.from(AVATAR_ALLOWED_MIMES).join(",")}
                    showUploadList={false}
                    beforeUpload={(file) => {
                      handleAvatarUpload(file as File);
                      return false;
                    }}
                  >
                    <Button icon={<CameraOutlined />} loading={avatarUploading}>
                      {user.avatar ? "更换头像" : "上传头像"}
                    </Button>
                  </Upload>
                  {user.avatar && (
                    <Button
                      danger
                      icon={<DeleteOutlined />}
                      onClick={handleAvatarDelete}
                    >
                      移除
                    </Button>
                  )}
                </div>
              </div>
            </div>

            <Form
              form={form}
              layout="vertical"
              initialValues={user}
              requiredMark={false}
              onFinish={submit}
            >
              <Form.Item label="账号">
                <Input value={user.username} disabled />
              </Form.Item>
              <Form.Item label="姓名" name="full_name" rules={[{ max: 128 }]}>
                <Input placeholder="如 张三" />
              </Form.Item>
              <Form.Item label="邮箱" name="email" rules={[{ type: "email" }]}>
                <Input placeholder="user@example.com" />
              </Form.Item>
              <Space>
                <Button type="primary" htmlType="submit">
                  保存
                </Button>
                <Button icon={<KeyOutlined />} onClick={() => setPwOpen(true)}>
                  修改密码
                </Button>
              </Space>
            </Form>
          </Card>
        </Col>
        <Col xs={24} md={10}>
          <Card title="外观" bordered={false}>
            <div style={{ marginBottom: 18 }}>
              <Typography.Text type="secondary">主题模式</Typography.Text>
              <div style={{ marginTop: 6 }}>
                <Segmented
                  value={mode}
                  onChange={(v) => setMode(v as "light" | "dark" | "auto")}
                  options={[
                    { value: "light", label: "浅色" },
                    { value: "dark", label: "深色" },
                    { value: "auto", label: "跟随系统" },
                  ]}
                />
              </div>
            </div>
            <div>
              <Typography.Text type="secondary">主色</Typography.Text>
              <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
                {(Object.keys(ACCENT_PRESETS) as AccentName[]).map((k) => (
                  <button
                    key={k}
                    onClick={() => setAccent(k)}
                    style={{
                      width: 36,
                      height: 36,
                      borderRadius: 10,
                      border:
                        accent === k
                          ? "3px solid rgba(0,0,0,0.55)"
                          : "1px solid rgba(125,125,140,0.4)",
                      background: ACCENT_PRESETS[k],
                      cursor: "pointer",
                      transition: "transform 0.15s",
                    }}
                    aria-label={k}
                  />
                ))}
              </div>
            </div>
          </Card>
          <Card title="账号信息" bordered={false} style={{ marginTop: 16 }}>
            <p>
              角色：
              {user.role === "admin" ? (
                <Tag color="purple">管理员</Tag>
              ) : (
                <Tag>普通用户</Tag>
              )}
            </p>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              注册于 {user.created_at}
            </Typography.Text>
          </Card>
        </Col>
      </Row>
      <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
        <Col xs={24}>
          <McpTokensCard />
        </Col>
      </Row>
      <ChangePasswordModal open={pwOpen} onClose={() => setPwOpen(false)} />
    </div>
  );
}

// --- MCP 接入（Agent 控制） ------------------------------------------------
// ShowDoc-style personal tokens: an MCP client (Claude Code / Cursor /
// any agent) connects to {origin}/api/mcp with
// `Authorization: Bearer slf_...` and acts as this user. The plaintext
// token is shown exactly once, on create/reset.
function McpTokensCard() {
  const { message } = AntdApp.useApp();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [created, setCreated] = useState<MCPTokenCreated | null>(null);
  const [createdViaReset, setCreatedViaReset] = useState(false);

  const endpoint = `${window.location.origin}/api/mcp`;

  const { data: tokens = [], isLoading } = useQuery({
    queryKey: ["mcp-tokens"],
    queryFn: () => mcpTokens.list(),
  });

  const invalidate = () =>
    qc.invalidateQueries({ queryKey: ["mcp-tokens"] });

  const createMut = useMutation({
    mutationFn: (n: string) => mcpTokens.create(n),
    onSuccess: (data) => {
      setName("");
      setCreatedViaReset(false);
      setCreated(data);
      invalidate();
    },
    onError: (e) => message.error(extractError(e, "创建 Token 失败")),
  });

  const revokeMut = useMutation({
    mutationFn: (id: number) => mcpTokens.revoke(id),
    onSuccess: () => {
      message.success("Token 已作废");
      invalidate();
    },
    onError: (e) => message.error(extractError(e, "作废失败")),
  });

  const resetMut = useMutation({
    mutationFn: (id: number) => mcpTokens.reset(id),
    onSuccess: (data) => {
      setCreatedViaReset(true);
      setCreated(data);
      invalidate();
    },
    onError: (e) => message.error(extractError(e, "重置失败")),
  });

  const copyText = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      message.success(`${label}已复制`);
    } catch {
      message.error("复制失败，请手动选中复制");
    }
  };

  const configJson = created
    ? JSON.stringify(
        {
          mcpServers: {
            "sl-flow": {
              type: "http",
              url: endpoint,
              headers: { Authorization: `Bearer ${created.token}` },
            },
          },
        },
        null,
        2,
      )
    : "";

  return (
    <Card
      title={
        <span>
          <RobotOutlined /> MCP 接入（Agent 控制）
        </span>
      }
      bordered={false}
    >
      <Typography.Paragraph type="secondary" style={{ marginBottom: 16 }}>
        让 Claude Code、Cursor 等 AI Agent 通过 MCP 直接操作 SL Flow
        （项目、需求、任务、缺陷、备忘录、评论等）。端点地址：
        <Typography.Text code copyable>
          {endpoint}
        </Typography.Text>
        。Token 以你的账号权限执行，泄露后请立即作废或重置；每人最多 10 个。
      </Typography.Paragraph>

      <Space.Compact style={{ width: "100%", maxWidth: 520, marginBottom: 16 }}>
        <Input
          placeholder="Token 名称，如 Claude Code / 我的 Agent"
          value={name}
          maxLength={64}
          onChange={(e) => setName(e.target.value)}
          onPressEnter={() => {
            if (name.trim()) createMut.mutate(name.trim());
          }}
        />
        <Button
          type="primary"
          icon={<PlusOutlined />}
          loading={createMut.isPending}
          disabled={!name.trim()}
          onClick={() => createMut.mutate(name.trim())}
        >
          添加新 Token
        </Button>
      </Space.Compact>

      {tokens.length === 0 && !isLoading ? (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="还没有 Token，添加一个后把配置粘贴到 Agent 客户端即可接入"
        />
      ) : (
        <div>
          {tokens.map((t) => (
            <div
              key={t.id}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                flexWrap: "wrap",
                padding: "10px 0",
                borderTop: "1px solid rgba(125,125,140,0.18)",
              }}
            >
              <div style={{ flex: 1, minWidth: 220 }}>
                <div style={{ fontWeight: 600 }}>
                  {t.name}{" "}
                  <Typography.Text code>{t.token_prefix}…</Typography.Text>
                </div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  创建于 {formatDate(t.created_at)} · 最近使用{" "}
                  {t.last_used_at ? formatDate(t.last_used_at) : "从未使用"}
                </Typography.Text>
              </div>
              <Space>
                <Popconfirm
                  title="重置这个 Token？"
                  description="旧 Token 将立即失效，使用旧 Token 的 Agent 必须更新配置为新 Token 才能继续访问。"
                  okText="重置"
                  cancelText="取消"
                  onConfirm={() => resetMut.mutate(t.id)}
                >
                  <Button
                    icon={<ReloadOutlined />}
                    loading={resetMut.isPending}
                  >
                    重置
                  </Button>
                </Popconfirm>
                <Popconfirm
                  title="作废这个 Token？"
                  description="作废后使用该 Token 的 Agent 将立即无法访问，此操作不可撤销。"
                  okText="作废"
                  okButtonProps={{ danger: true }}
                  cancelText="取消"
                  onConfirm={() => revokeMut.mutate(t.id)}
                >
                  <Button
                    danger
                    icon={<StopOutlined />}
                    loading={revokeMut.isPending}
                  >
                    作废
                  </Button>
                </Popconfirm>
              </Space>
            </div>
          ))}
        </div>
      )}

      <Modal
        open={!!created}
        title={createdViaReset ? "Token 已重置" : "Token 已创建"}
        onCancel={() => setCreated(null)}
        footer={[
          <Button key="close" type="primary" onClick={() => setCreated(null)}>
            我已保存，关闭
          </Button>,
        ]}
        width={640}
      >
        <Alert
          type="warning"
          showIcon
          message="明文 Token 只显示这一次，关闭后无法再查看，请立即复制保存。"
          style={{ marginBottom: 16 }}
        />
        <Typography.Text strong>Token</Typography.Text>
        <Space.Compact style={{ width: "100%", margin: "6px 0 16px" }}>
          <Input readOnly value={created?.token} />
          <Button
            icon={<CopyOutlined />}
            onClick={() => created && copyText(created.token, "Token")}
          >
            复制
          </Button>
        </Space.Compact>
        <Typography.Text strong>
          客户端配置（Claude Code .mcp.json / Cursor mcp.json，可直接粘贴）
        </Typography.Text>
        <pre
          style={{
            background: "rgba(125,125,140,0.12)",
            borderRadius: 8,
            padding: 12,
            margin: "6px 0 12px",
            overflowX: "auto",
            fontSize: 12,
          }}
        >
          {configJson}
        </pre>
        <Button
          icon={<CopyOutlined />}
          onClick={() => copyText(configJson, "配置")}
        >
          复制配置 JSON
        </Button>
      </Modal>
    </Card>
  );
}
