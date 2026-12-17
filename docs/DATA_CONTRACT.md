# 入力データ契約・正規化仕様

## 共通
26テーブルの項目は table_dictionary.csv と ../templates/silver/ を参照。DataFrameの列名を合わせる。PK/FKのIDは文字列で統一し、物量単位を各品目のbase_uomへ変換（参考の化学モデルはt）。費用・価格は共通通貨の同一金額単位へ正規化する。単位換算・通貨換算はこのライブラリでは実施しない。日付は単一タイムゾーンで正規化したISO文字列/naive Timestamp。プランはas_of当日を0日目とし、horizon_days日間の整数日バケットを対象にする。部分実績は当日開始の残存能力に合わせる。マスターの有効期間は [valid_from,valid_to) で、recorded_at がある場合は as_of 以前の記録のみ。期間途中に現在有効なマスターが失効する場合はfail closed。将来適用予定の新マスターは自動で切り替えない。完全な時点再現にはイベントの記録時刻を含む履歴スナップショットが必要。

## 最適化のテーブル別規約

- m_item / m_item_location: 使用可能な品目×拠点を列挙。製造拠点・顧客納入先・代替拠点を含む。max_stock_qtyは物理上限、safety_stock_qtyは目標（追加列safety_stock_penaltyがあればソフト制約）。storage_resource_idを設定した場合、追加列storage_capacity_per_unit（既定1）を用いて日末の在庫占有を共有容量に計上。利用不可・予約済在庫を固定占有とみなす。予約在庫のある入力は既定で拒否する。引当と受注を残分へ明示的にネット化した上でのみ allow_unallocated_reserved=True を使う。
- m_sourcing_option: APPROVEDのみ。procurement_lead_timeは日数（輸送を分離する場合は準備のみ）。min_order_qtyはMOQ、有限のcapacity_resource_idか追加列max_order_qty必須。輸送レーン参照がある場合、当該リードタイムと費用を加算。受入日時は信頼できる見込みを使用すること。
- m_transport_lane: 日数、品目グループ（単一分類、nullは全分類許容と明示的に解釈）。輸送経路に乗せられる品目の条件が複雑な場合は事前に品目別に展開／フィルタ。拠点移動は最低1日。出荷拠点の在庫を減らし、到着日に増やす。輸送能力は出発日当たり使用量。
- m_process_route: APPROVEDのみ。route_idは一つの固定バッチ製造ルート・版。target_item_idの産出数量がmin/max_batch_qty以内。複数サイズが必要なら別ルートに展開する。
- m_process_operation: setup_time, processing_time, waiting_time, release_timeは時間（h）。日次プランでは工程期間を最低24hとする保守的な近似。実行中の段取り時間を直接最適化しない。reference_batch_qtyは参照用で、m_operation_material.quantity_per_batchは**ルート1バッチを実行する際の工程別総入出力**として正規化する（異なる工程ロットは前処理で換算）。
- m_operation_dependency: FS (finish-start) のみ、min_time_lagはh。工程の同時進行は独立先行なし工程として表現できるが、overlap_allowed=true、max_time_lagは未対応のため拒否する。明示された工程順序はDAGであること。工程間搬送があるなら経路と工程依存として明示。工程先行のない工程は同時開始とする。
- m_operation_material: INPUT、OUTPUT、WASTE。quantity_per_batchは投入総量または歩留まり反映済みの正味産出量。yield_rateは情報項目で、数量に二重適用しない。flow_time_offsetは工程開始からのh、入力は既定0、産出は既定工程完了。入力日は切捨て、出力日は切上げ。WASTEは在庫品目として明示し保管上限等を持たせる（無期限の自動廃棄なし）。alternative_group_idによる曖昧なORは拒否し、代替マスターを使用する。
- m_material_substitution: substitution_id, original_item_id, substitute_item_id, operation_id, substitution_ratio（元原料1単位当たり必要代替量）, approval_status。承認済みの全量代替候補をルートバリアントに展開。ブレンド比率の連続最適化、連鎖代替未対応。組合せ爆発防止で既定64バリアント/ルート。
- m_operation_resource: required_qty_per_batch + fixed_usage_qtyを1ルートバッチの能力使用量とする。usage_start_offset, usage_durationはh。期間をまたぐと均等配分。代替設備は別の承認ルートへ展開（alternative_group_idのOR未対応）。
- m_resource / f_resource_capacity: resource_idは共有制約の一意ID。各使用量の単位はcapacity_uomと同じ。1日1行、period_start 当日00:00、period_end 翌日00:00。available_capacityを総能力としmaintenance_capacity_lossを減算する。DOWN/OFFLINE/CLOSEDなら0。実行済み／既発注予約分は二重計上しないよう、残存能力又はfixed_resource_usageで統一。未設定の日は無限大ではなくエラー。
- m_customer_qualification: APPROVEDであり顧客・製品・任意の納入拠点が一致し、製造元拠点・ルートが一致する在庫プールだけを出荷可。明示的なDENIED/REJECTED/PROHIBITEDを優先。既定では未登録も販売不可。approved_material_id / approved_supplier_id / application / quality_spec_idが必要な認定は、原料系譜や検査仕様を追跡していないため、該当する別の非制限認定がなければ供給をブロックする。ルールが複雑な場合はプラン投入前に有効な許可組合せへ展開が必要。require_qualification=False は認定不要な品目だけが対象となる場合に使用。
- m_sales_contract: min_supply_qtyは参考の期間条件。追加列min_supply_qty_remaining_horizonで「今回の計画期間内の残存義務量」をハード制約化。価格改定条件・違約条件の文章は構造化済み価格・ペナルティに変換する必要がある。
- f_inventory: as_of以前の直近**完全スナップショット**を利用。不完全差分スナップショットで使わない。on_hand_qty/reserved_qty、AVAILABLE/RELEASED/FREEのみ利用可能。追加列route_id, origin_location_idを供給由来として保持。製造元が不明な場合は工場／ルート認定のある顧客には供給不可。expiry_dateは当日開始時に失効。新規生産・購入でshelf_life_daysがホライズンより短い品目は拒否（ロットコホートモデル別途）。受注とロット引当の詳細は未実装。
- f_sales_order: open order残量=order_qty-delivered_qty。納入先ship_to_location_idを拠点として持つ。order_date未指定はas_of、promised_delivery_date（欠損時requested_delivery_date）が期限。ホライズン内期限の注文のみ対象。期限後の納入可、late_penaltyは数量・日あたり。追加列shortage_penalty_per_unitで注文別ペナルティ、demand_type=FORECASTは契約の確定供給義務にカウントしない。過去の完了注文は予測に利用し、計画から除外。
- f_purchase_order: 未入荷残を固定入荷。既発注分の費用は新規発注費用に重ねない。未入荷の予定日が過去なら更新するまでエラー。
- f_production_order / f_production_operation / f_transfer_order: 未完了行がある場合、残りの入出力・資源使用をfixed_flowsとfixed_resource_usageで明示するまでエラー。既存コミットメントを勝手に取消・再計画しない。製造指図の数量を残存工程へ自動展開する機能は未実装。
- fixed_flows（追加引数）: date,item_id,location_id,quantity（正=供給、負=消費）, route_id,origin_location_id（正の供給の由来）。負の固定フローは品目・拠点の利用可能プールから消費、詳細なロット指定は前処理。fixed_resource_usage: date,resource_id,quantity。輸送中分の出荷済数量と受入予定を二重消費にしない。
- m_cost_rate: 変動費のみ、対応組合せは ROUTE/BATCH, OPERATION/BATCH, RESOURCE/UNIT, ITEM/UNIT_DAY（保管）, ITEM/DISPOSAL_UNIT（期限廃棄）。cost_target_idは該当ID。調達単価及び輸送費は各経路マスターを使用。重複レートを入れない。未対応変動費は警告し計算対象外。固定費・埋没費用・既存在庫の簿価・契約固定額を利益と混同しない。
- m_changeover: resource_id,from_item_id,to_item_id,changeover_time(h),changeover_cost。単一設備小規模順序付け関数で使用。登録なしの異品目遷移は不可。MILPへは直接取り込まない。
- f_execution_event: event_typeはPURCHASE_RECEIPT/RECEIPT/GOODS_RECEIPT、CONSUME/MATERIAL_CONSUMPTION、PRODUCE/PRODUCTION_OUTPUT、OPERATION_COMPLETE等に統一。order_idは発注明細・製造実行を対応付けるID。歩留まりは投入量と対象製品産出量の比（すべて同じ質量基準）。最終受入実績を完全受入POと紐づけて調達全体LTを推定。
- [予測消込](予測消込.md) はSilverから集計と受注明細の2表を毎日生成する。f_sales_order.consumes_forecast は省略時に全件対象。false は受注残のまま計画に含め、通常需要の学習と消込から除外する。
- f_demand_forecast: 消込前の総量。同一キー×期間×版に1行。forecast_basis=DELIVERY の予測のみ疑似受注生成。order-intake予測と配送需要を混同しない。net_forecastは一版のみ。統計モデルの学習は過去の完了期間に限定し、顧客／品目／販路／納入先別に行う。観測されなかった期間が欠測かゼロ需要かは入力者が保証する。
- m_location/m_party: ID整合・メタ情報のため保持。地理・サプライヤー階層・外部リスクは自動推論しない。

## 能力・コスト・リスク評価の範囲
日次MILPは連産品・複数工程・代替原料・共有能力・拠点間移送を同じモデルに入れるが、詳細時間・予約・品質・物理安全の全制約を証明するものではない。調達価格・コスト・能力・需要の入力は決定論的。Monte Carloは単一品目の独立需要と入荷遅延／停止をサンプリングする別モジュールで、相関や再計画付きの全社確率モデルは未実装。目的最適性と現場実行可否を分離して評価する。
