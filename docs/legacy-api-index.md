# 旧 FastAPI 接口索引

从 bond-web 0ae85ab 的 backend/app/api 静态路由声明提取，共 204 条。表中保留路由前缀和源码行，业务权限、迁移状态及验收用例见[功能对照表](legacy-feature-matrix.md)。FastAPI 自动生成的文档入口与 SPA 静态路由另见旧 main.py。

## bond_routes.py

源码路径 backend/app/api/bond_routes.py。主应用挂载别名 bond_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/bond/applications/batch | 69 |
| GET | /api/bond/applications | 80 |
| GET | /api/bond/applications/due | 89 |
| GET | /api/bond/applications/{application_id} | 96 |
| POST | /api/bond/applications/{application_id}/advance | 106 |
| POST | /api/bond/applications/{application_id}/status | 118 |
| POST | /api/bond/applications/{application_id}/draft | 130 |
| POST | /api/bond/applications/{application_id}/send | 141 |
| POST | /api/bond/credentials | 152 |
| GET | /api/bond/templates | 166 |
| PUT | /api/bond/templates/{stage} | 176 |

## mail_address_book_routes.py

源码路径 backend/app/api/mail_address_book_routes.py。主应用挂载别名 mail_address_book_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/address-book/mailboxes | 359 |
| GET | /api/mail/address-book/mailboxes/{mailbox}/counterparts | 368 |
| GET | /api/mail/address-book/cases | 617 |
| GET | /api/mail/address-book/cases/{case_no}/counterparts | 626 |
| GET | /api/mail/conversations/resolve | 713 |

## mail_auto_reply_routes.py

源码路径 backend/app/api/mail_auto_reply_routes.py。主应用挂载别名 mail_auto_reply_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| PATCH | /api/mail/threads/{thread_id}/auto-reply | 66 |
| POST | /api/mail/threads/{thread_id}/resume-auto-reply | 87 |
| POST | /api/mail/messages/{message_id}/reclassify | 101 |

## mail_batch_routes.py

源码路径 backend/app/api/mail_batch_routes.py。主应用挂载别名 mail_batch_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/threads/batch | 232 |
| POST | /api/mail/threads/batch-intro-drafts | 305 |
| GET | /api/mail/batch-send/candidates | 457 |
| POST | /api/mail/threads/batch-send | 518 |

## mail_campaign_routes.py

源码路径 backend/app/api/mail_campaign_routes.py。主应用挂载别名 mail_campaign_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/campaigns/settings | 110 |
| POST | /api/mail/campaigns | 129 |
| GET | /api/mail/campaigns | 148 |
| GET | /api/mail/campaigns/{campaign_id} | 158 |
| PATCH | /api/mail/campaigns/{campaign_id} | 169 |
| POST | /api/mail/campaigns/{campaign_id}/confirm | 190 |
| POST | /api/mail/campaigns/{campaign_id}/pause | 203 |
| POST | /api/mail/campaigns/{campaign_id}/resume | 213 |
| POST | /api/mail/campaigns/{campaign_id}/stop | 223 |
| POST | /api/mail/campaigns/{campaign_id}/retry | 233 |
| POST | /api/mail/campaigns/{campaign_id}/recipients | 248 |
| DELETE | /api/mail/campaigns/{campaign_id}/recipients/{recipient_id} | 259 |

## mail_draft_routes.py

源码路径 backend/app/api/mail_draft_routes.py。主应用挂载别名 mail_draft_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/threads/{thread_id}/drafts | 52 |
| POST | /api/mail/threads/{thread_id}/drafts | 84 |

## mail_followup_routes.py

源码路径 backend/app/api/mail_followup_routes.py。主应用挂载别名 mail_followup_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/threads/{thread_id}/followup | 87 |
| GET | /api/mail/threads/{thread_id}/followup | 106 |
| GET | /api/mail/followups | 118 |
| PATCH | /api/mail/followups/{schedule_id} | 131 |
| POST | /api/mail/followups/{schedule_id}/pause | 149 |
| POST | /api/mail/followups/{schedule_id}/resume | 162 |
| POST | /api/mail/followups/{schedule_id}/stop | 175 |

## mail_inbound.py

源码路径 backend/app/api/mail_inbound.py。主应用挂载别名 mail_inbound_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/inbound | 86 |

## mail_intro_draft_routes.py

源码路径 backend/app/api/mail_intro_draft_routes.py。主应用挂载别名 mail_intro_draft_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/threads/{thread_id}/intro-drafts | 118 |
| POST | /api/mail/threads/{thread_id}/intro-drafts | 129 |
| POST | /api/mail/threads/{thread_id}/direct-intro-drafts | 152 |

## mail_intro_profile_routes.py

源码路径 backend/app/api/mail_intro_profile_routes.py。主应用挂载别名 mail_intro_profile_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/cases/{case_no}/mail/intro-profile | 285 |
| PUT | /api/cases/{case_no}/mail/intro-profile | 295 |
| POST | /api/cases/{case_no}/mail/intro-profile/generate | 371 |

## mail_profile_document_routes.py

源码路径 backend/app/api/mail_profile_document_routes.py。主应用挂载别名 mail_profile_document_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/sender-profiles/{profile_id}/documents | 316 |
| POST | /api/mail/sender-profiles/{profile_id}/documents | 325 |
| GET | /api/mail/sender-profiles/{profile_id}/documents/{doc_id}/file | 335 |
| DELETE | /api/mail/sender-profiles/{profile_id}/documents/{doc_id} | 345 |
| POST | /api/mail/sender-profiles/{profile_id}/documents/{doc_id}/extract | 354 |
| GET | /api/mail/contacts/{contact_id}/documents | 373 |
| POST | /api/mail/contacts/{contact_id}/documents | 382 |
| GET | /api/mail/contacts/{contact_id}/documents/{doc_id}/file | 392 |
| DELETE | /api/mail/contacts/{contact_id}/documents/{doc_id} | 402 |
| POST | /api/mail/contacts/{contact_id}/documents/{doc_id}/extract | 411 |

## mail_recipient_import_routes.py

源码路径 backend/app/api/mail_recipient_import_routes.py。主应用挂载别名 mail_recipient_import_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/contact-imports | 85 |
| GET | /api/mail/contact-imports | 132 |
| GET | /api/mail/contact-imports/{import_id}/file | 151 |
| DELETE | /api/mail/contact-imports/{import_id} | 163 |

## mail_recipient_routes.py

源码路径 backend/app/api/mail_recipient_routes.py。主应用挂载别名 mail_recipient_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/cases/{case_no}/mail/recipient-documents | 139 |
| GET | /api/cases/{case_no}/mail/recipient-documents | 238 |
| DELETE | /api/cases/{case_no}/mail/recipient-documents/{doc_id} | 248 |
| GET | /api/cases/{case_no}/mail/recipient-candidates | 260 |
| POST | /api/cases/{case_no}/mail/recipient-candidates/import | 274 |

## mail_requirement_routes.py

源码路径 backend/app/api/mail_requirement_routes.py。主应用挂载别名 mail_requirement_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/cases/{case_no}/requirement-docs | 87 |
| GET | /api/cases/{case_no}/requirement-docs | 123 |
| GET | /api/cases/{case_no}/requirement-docs/{doc_id}/file | 133 |
| POST | /api/cases/{case_no}/requirement-docs/{doc_id}/reparse | 147 |
| DELETE | /api/cases/{case_no}/requirement-docs/{doc_id} | 160 |

## mail_routes.py

源码路径 backend/app/api/mail_routes.py。主应用挂载别名 mail_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/contacts | 244 |
| POST | /api/mail/contacts | 288 |
| PATCH | /api/mail/contacts/{contact_id} | 311 |
| DELETE | /api/mail/contacts/{contact_id} | 333 |
| GET | /api/cases/{case_no}/mail/contacts | 343 |
| POST | /api/cases/{case_no}/mail/contacts | 352 |
| DELETE | /api/cases/{case_no}/mail/contacts | 364 |
| GET | /api/cases/{case_no}/mail/settings | 376 |
| PUT | /api/cases/{case_no}/mail/settings | 387 |
| GET | /api/cases/{case_no}/mail/senders | 426 |
| POST | /api/cases/{case_no}/mail/senders | 435 |
| DELETE | /api/cases/{case_no}/mail/senders | 455 |
| PATCH | /api/cases/{case_no}/mail/senders/{email} | 468 |
| GET | /api/mail/health-summary | 488 |
| GET | /api/mail/accounts | 547 |
| POST | /api/mail/accounts/sync | 556 |
| POST | /api/mail/accounts/{email}/scan | 613 |
| GET | /api/mail/smtp-accounts | 681 |
| POST | /api/mail/smtp-accounts/bulk | 689 |
| PUT | /api/mail/smtp-accounts/{mailbox} | 764 |
| DELETE | /api/mail/smtp-accounts/{mailbox} | 797 |
| PATCH | /api/mail/smtp-accounts/{mailbox}/password | 811 |
| GET | /api/mail/domains | 840 |
| GET | /api/mail/domains/health | 847 |
| POST | /api/mail/domains/{domain}/probe | 858 |
| POST | /api/cases/{case_no}/mail/recipient-contacts | 942 |

## mail_send_routes.py

源码路径 backend/app/api/mail_send_routes.py。主应用挂载别名 mail_send_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/drafts/{draft_id}/attachment | 152 |
| POST | /api/mail/drafts/{draft_id}/attachment/{index} | 219 |
| POST | /api/mail/drafts/{draft_id}/attachments | 252 |
| POST | /api/mail/drafts/{draft_id}/attachments/merged | 277 |
| DELETE | /api/mail/drafts/{draft_id}/attachment/{index} | 304 |
| POST | /api/mail/threads/{thread_id}/send | 325 |
| PATCH | /api/mail/drafts/{draft_id} | 376 |
| POST | /api/mail/drafts/{draft_id}/accept | 406 |
| POST | /api/mail/drafts/{draft_id}/reject | 418 |

## mail_sender_profile_import_routes.py

源码路径 backend/app/api/mail_sender_profile_import_routes.py。主应用挂载别名 mail_sender_profile_import_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/sender-profile-imports | 93 |
| GET | /api/mail/sender-profile-imports | 134 |
| GET | /api/mail/sender-profile-imports/{import_id}/file | 154 |
| DELETE | /api/mail/sender-profile-imports/{import_id} | 166 |

## mail_sender_profile_routes.py

源码路径 backend/app/api/mail_sender_profile_routes.py。主应用挂载别名 mail_sender_profile_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/sender-profiles | 117 |
| GET | /api/cases/{case_no}/mail/sender-profiles | 136 |
| POST | /api/mail/sender-profiles | 172 |
| PATCH | /api/mail/sender-profiles/{profile_id} | 216 |
| DELETE | /api/mail/sender-profiles/{profile_id} | 246 |

## mail_thread_manage_routes.py

源码路径 backend/app/api/mail_thread_manage_routes.py。主应用挂载别名 mail_thread_manage_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/mail/threads/{thread_id}/archive | 83 |
| POST | /api/mail/threads/{thread_id}/restore | 94 |
| POST | /api/mail/threads/bulk-archive | 109 |

## mail_thread_routes.py

源码路径 backend/app/api/mail_thread_routes.py。主应用挂载别名 mail_thread_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/mail/threads | 634 |
| GET | /api/mail/threads/{thread_id} | 737 |
| POST | /api/mail/threads/{thread_id}/read | 768 |
| GET | /api/mail/threads/{thread_id}/messages | 859 |
| GET | /api/mail/messages/{message_id}/attachments/{attachment_id} | 1019 |
| POST | /api/mail/threads/{thread_id}/refresh-delivery | 1051 |
| POST | /api/mail/threads | 1510 |

## performance_routes.py

源码路径 backend/app/api/performance_routes.py。主应用挂载别名 performance_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/admin/performance/recognition | 15 |
| GET | /api/admin/performance/model-routing | 36 |
| GET | /api/admin/performance/upload | 65 |

## registry_routes.py

源码路径 backend/app/api/registry_routes.py。主应用挂载别名 registry_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/registry/captures | 68 |
| POST | /api/registry/query-log | 90 |
| GET | /api/registry/captures | 105 |
| GET | /api/registry/lookup | 115 |
| GET | /api/registry/token | 129 |
| POST | /api/registry/token | 135 |
| DELETE | /api/registry/token | 145 |
| DELETE | /api/registry/cases/{case_no}/registry-items | 151 |
| GET | /api/registry/case-counts | 172 |
| GET | /api/registry/search-url | 198 |
| POST | /api/registry/import | 206 |
| GET | /api/registry/cases/{case_no}/registry-lookup | 272 |

## routes.py

源码路径 backend/app/api/routes.py。主应用挂载别名 router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| GET | /api/health | 502 |
| GET | /api/auth/config | 521 |
| POST | /api/auth/register | 528 |
| POST | /api/auth/login | 554 |
| POST | /api/auth/logout | 579 |
| GET | /api/auth/me | 589 |
| GET | /api/users | 595 |
| POST | /api/users | 615 |
| PATCH | /api/users/{user_id} | 633 |
| GET | /api/meta | 699 |
| GET | /api/address/config | 705 |
| POST | /api/address/verify | 716 |
| GET | /api/cases/{case_no}/address-check | 749 |
| POST | /api/address/smarty-screenshot | 786 |
| POST | /api/cases/{case_no}/address-check | 810 |
| POST | /api/address-check/batch | 840 |
| POST | /api/address/osm | 863 |
| GET | /api/address/streetview | 880 |
| GET | /api/settings | 893 |
| PUT | /api/settings | 898 |
| GET | /api/forms/templates | 919 |
| GET | /api/forms/templates/{template_id} | 925 |
| POST | /api/forms/preflight | 935 |
| POST | /api/forms/suggest | 948 |
| POST | /api/forms/fill | 959 |
| GET | /api/forms/exports | 973 |
| GET | /api/forms/exports/{export_id}/file | 982 |
| DELETE | /api/forms/exports/{export_id} | 996 |
| POST | /api/forms/inspect | 1018 |
| GET | /api/cases | 1079 |
| POST | /api/cases | 1133 |
| POST | /api/cases/delete-impact | 1230 |
| POST | /api/cases/bulk-delete | 1247 |
| DELETE | /api/cases/{case_no} | 1253 |
| GET | /api/jobs/{job_id} | 1259 |
| GET | /api/cases/{case_no}/jobs | 1266 |
| POST | /api/jobs/{job_id}/retry | 1276 |
| POST | /api/jobs/{job_id}/cancel | 1286 |
| POST | /api/cases/{case_no}/documents | 1297 |
| GET | /api/cases/{case_no} | 1318 |
| POST | /api/cases/{case_no}/reprocess | 1325 |
| POST | /api/cases/{case_no}/archive | 1336 |
| PATCH | /api/cases/{case_no}/fields/{field_key:path} | 1365 |
| PATCH | /api/cases/{case_no}/owner | 1406 |
| GET | /api/cases/{case_no}/export | 1421 |
| GET | /api/documents/{doc_id}/file | 1449 |
| GET | /api/documents/{doc_id}/text | 1462 |
| GET | /api/cases/{case_no}/attachments | 1483 |
| POST | /api/cases/{case_no}/attachments | 1491 |
| GET | /api/attachments/{attachment_id}/file | 1526 |
| DELETE | /api/attachments/{attachment_id} | 1540 |

## upload_batch_routes.py

源码路径 backend/app/api/upload_batch_routes.py。主应用挂载别名 upload_batch_router。

| 方法 | 路径 | 源码行 |
| --- | --- | --- |
| POST | /api/upload-batches | 80 |
| GET | /api/upload-batches | 111 |
| GET | /api/upload-batches/{batch_token} | 122 |
| GET | /api/upload-batches/{batch_token}/files/{file_token} | 136 |
| PUT | /api/upload-batches/{batch_token}/files/{file_token}/chunks/{chunk_index} | 149 |
| POST | /api/upload-batches/{batch_token}/files/{file_token}/skip | 231 |
| POST | /api/upload-batches/{batch_token}/files/{file_token}/complete | 248 |
| POST | /api/upload-batches/{batch_token}/cases/{case_token}/finalize | 264 |
| POST | /api/upload-batches/{batch_token}/cancel | 278 |
