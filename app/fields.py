"""合同字段定义与模型输出结构。"""

from typing import Literal

from pydantic import BaseModel, Field

FieldKey = Literal[
    "contract_title",
    "party_a",
    "party_b",
    "subject",
    "amount",
    "payment",
    "term",
    "breach",
    "termination",
    "dispute",
    "effective",
    "signed_date",
]

FIELD_LABELS: dict[str, str] = {
    "contract_title": "合同名称",
    "party_a": "甲方",
    "party_b": "乙方",
    "subject": "标的与内容",
    "amount": "合同金额",
    "payment": "付款方式",
    "term": "履行期限",
    "breach": "违约责任",
    "termination": "解除条件",
    "dispute": "争议解决",
    "effective": "生效条件",
    "signed_date": "签署日期",
}

FIELD_HINTS: dict[str, str] = {
    "contract_title": "合同标题，如《XX采购合同》",
    "party_a": "甲方全称，含统一社会信用代码（如有）",
    "party_b": "乙方全称，含统一社会信用代码（如有）",
    "subject": "采购货物、服务或工程的具体内容与范围",
    "amount": "合同总金额，必须带币种，含税与否照抄原文",
    "payment": "付款方式与分期节点，每一期单独一条",
    "term": "交付期、服务期、合同有效期，含起止时间",
    "breach": "违约责任条款，包括违约金比例或计算方式",
    "termination": "合同解除或终止的条件",
    "dispute": "争议解决方式，包括管辖法院或仲裁机构",
    "effective": "合同生效条件，如签字盖章之日起生效",
    "signed_date": "双方签署日期，格式照抄原文",
}

MULTI_VALUE_KEYS = {"payment"}

FIELD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "contract_title": ("合同", "协议"),
    "party_a": ("甲方", "买方", "委托方", "采购方"),
    "party_b": ("乙方", "卖方", "受托方", "供应方"),
    "subject": ("标的", "货物", "服务内容", "范围", "型号", "规格"),
    "amount": ("总价", "总额", "总金额", "合同金额", "价款", "人民币", "￥"),
    "payment": ("付款", "支付", "预付", "尾款", "分期", "结算"),
    "term": ("期限", "交付", "服务期", "有效期", "自", "至"),
    "breach": ("违约", "赔偿", "滞纳金"),
    "termination": ("解除", "终止", "中止"),
    "dispute": ("争议", "仲裁", "诉讼", "管辖", "法院"),
    "effective": ("生效", "签字", "盖章"),
    "signed_date": ("签署", "签订", "年月日"),
}


class FieldHit(BaseModel):
    key: FieldKey = Field(description="字段名，只能取给定的 key")
    value: str = Field(description="字段值，可直接展示的完整表述")
    quote: str = Field(description="原文摘录，必须从输入片段逐字复制，不得改写")
    page: int | None = Field(default=None, description="页码，从 1 开始")


class ChunkExtraction(BaseModel):
    fields: list[FieldHit] = Field(default_factory=list, description="片段中明确出现的字段；没有把握就不要输出")
