# Refactor quét ảnh Zalo

Mốc trước refactor: commit `8d1bd31`. Các bản xuất và sao lưu QuickCode tại máy được giữ ngoài Git.

## Thiết kế

Extension tự khoanh lượt bằng hai mốc `#OCR`, lọc ảnh ngay trong Chrome, lưu tạm ảnh được chọn và tải chúng theo gói. Backend xác nhận từng ID ảnh, lưu hàng đợi bền vững, gọi Gemini rồi đồng bộ QuickCode. Gửi lại cùng ID trong cùng lượt không cộng thêm. Cùng ảnh trong một lượt mới vẫn được tính theo nghiệp vụ hiện tại.

## Checklist

- [x] Chụp mốc mã hiện tại bằng commit.
- [x] API nhận gói ảnh, báo ID đã lưu và phục hồi lượt đang tải dở.
- [x] Hàng đợi bền vững, worker Gemini và đồng bộ QuickCode.
- [x] Extension lọc OCR cục bộ, đóng gói ứng viên và lưu tiến độ.
- [x] Thêm chế độ tự quét bằng tab chạy riêng, lưu cấu hình và mở lại tab qua Chrome alarm.
- [x] Kiểm thử backend với 30 ảnh ứng viên: lưu 20, gửi 10 ảnh còn thiếu, gửi lại cùng lượt và gửi cùng ảnh trong lượt mới.
- [x] Thêm đăng nhập, vai trò Admin/Tra cứu và mã riêng cho extension tải ảnh.
- [x] Thêm nhóm nhận thông báo `@All ngưng {tên mục QuickCode}` khi mục đạt đủ lượt.
- [ ] Xác nhận thao tác chọn thẻ @All trong nhóm thử thật trên Zalo Web.
- [ ] Kiểm thử đầu cuối trên Chrome: 100 ảnh nguồn → lọc khoảng 30 → ngắt mạng → tiếp tục đúng ảnh thiếu.
- [ ] Kiểm thử thực tế hai lượt 200 ảnh trên Zalo Web và kết quả Gemini.

## Nhật ký

- Đã tạo commit mốc `8d1bd31` và thống nhất thứ tự triển khai: backend, extension, tự động hóa và kiểm thử.
- Backend xác nhận từng ảnh sau khi lưu SQLite. Worker giữ bước đọc và bước cộng riêng, thử lại có giới hạn. Ảnh cùng ID trong lượt khác vẫn được xử lý theo yêu cầu hiện tại.
- Extension lưu ảnh ứng viên chưa được xác nhận bằng IndexedDB, lưu biên và danh sách ảnh đang quét để đợt mới không thay đổi phạm vi lượt cũ. Giữ cả ảnh có nhãn gần giống, có chuỗi nghi là mã hoặc OCR quá mờ. Ảnh đã xác nhận được xóa khỏi bộ đệm tải.
- Kiểm thử API/worker dùng phản hồi Gemini giả lập. Chưa xác nhận lấy đủ 200 ảnh thật trong lịch sử Zalo hoặc thao tác tự quét sau khi mở lại Chrome bằng tài khoản thật.
- Kiểm tra đã chạy: 36 test Python, bộ test extension JavaScript, build tài nguyên OCR, và Tesseract `vie+eng` đọc đúng mã `K380` trên ảnh mẫu tạo riêng. Ảnh mẫu chạy ở tiến trình Node, còn OCR bên trong Chrome cần kiểm thử đầu cuối.
- Backend đã nạp cấu hình từ `ocr_tool/.env` khi khởi động. Biến môi trường đặt sẵn vẫn được ưu tiên. File chứa key nằm ngoài Git.
- Đã thử Gemini thật bằng ảnh tự tạo. Backend lưu ảnh thử, Gemini đọc đúng `K380` và QuickCode thử nghiệm tăng từ 0 lên 1. Tiến trình backend tại `127.0.0.1:8765` đã được chạy và xác nhận mở được QuickCode, với API tải theo lượt đã bật.
- Đã thêm đăng nhập cho server chung. Tài khoản tra cứu xem được danh sách QuickCode và tra mã OCR theo ngày. Admin có quyền quản lý và cấp tài khoản. Kiểm thử xác nhận tài khoản tra cứu bị chặn khi vào API sửa mã, ảnh bằng chứng và bảng điều khiển bot. Tổng 38 test Python và bộ test extension đều qua.
- Đã cấp tài khoản admin và tài khoản tra cứu trên máy hiện tại, khởi động lại backend và xác nhận cả hai đăng nhập tại cổng 8765. Trang quản lý trả 403 cho tài khoản tra cứu. Mật khẩu chỉ lưu dưới dạng hash trong cơ sở dữ liệu tài khoản cục bộ.
- Đã kiểm chứng một lượt Zalo thật gồm 1 ảnh. Extension gửi mốc, lọc và tải ảnh thành công. Gemini trả mã hợp lệ, backend ghi `unmatched` vì QuickCode chưa có mục khớp. Ca có lượt cộng thật trên dữ liệu Zalo và các ca nhiều ảnh vẫn cần thử.
- Đã kiểm chứng thêm một lượt Zalo thật có mã khớp QuickCode. Cùng ảnh được quét trong lượt mới, backend báo `counted`, có đúng một bản ghi cộng và QuickCode hiện đã dùng 1 lượt. Các ca nhiều ảnh và mất mạng trong Chrome vẫn cần thử.
- Extension tạo mốc mới theo dạng `#OCR-041226-QUANGNGUYEN-GX`. Từ bản 0.7.29, quét tự động dùng tên người gửi ảnh. Trong nhóm, tên lấy từ người gửi ảnh đầu tiên theo thời gian, dùng ID người gửi nếu tên chưa hiển thị. Nút tạo mốc thủ công dùng tên chat đang mở. Tên được bỏ dấu và khoảng trắng. Mốc cũ vẫn nhận diện được.
- Ô **Tên miền máy chủ** trong extension chấp nhận tên miền trần, ví dụ `webavc.vn`, và tự dùng HTTPS. Khi đổi máy chủ, extension không mang mã kết nối cũ sang địa chỉ mới.
- Thông báo nhóm dùng cùng điều kiện với QuickCode `used >= limit`. Mỗi lần một mục từ dưới hạn mức lên đủ lượt, báo một lần cho mỗi nhóm. Khi bật lần đầu, ghi nhận các mục đã đầy sẵn để tránh gửi dồn. Khi Zalo không có gợi ý @All, extension báo lỗi; nếu đã bấm gửi nhưng chưa xác nhận được thì dừng gửi lặp.
- Tài khoản thường được xem trang Số liệu OCR Zalo, có nhật ký và đối chiếu QuickCode. Đường dẫn chia sẻ trực tiếp mở lại trang OCR sau khi đăng nhập. Trang QuickCode của admin dùng dữ liệu server qua cả địa chỉ HTTPS.
- Tài khoản thường dùng cùng giao diện và quyền cấu hình QuickCode như admin. Có thể tăng giảm số đã dùng, đổi hạn mức, thêm sửa xóa mọi mục, nhập xuất JSON và đổi chế độ so khớp. Nhập thay dữ liệu sẽ hỏi xác nhận và lưu bản sao trước khi thay. Các trang quản trị hệ thống giữ quyền admin.
- Extension có phần **Trạng thái dữ liệu trên máy chủ** để xem lượt và tiến độ từng ảnh. Admin có **Nhật ký** để xem sự kiện nhận ảnh, đọc Gemini, đồng bộ QuickCode và xác nhận gửi tin Zalo. Lịch sử sự kiện chi tiết bắt đầu từ lúc cập nhật.
- Admin có trang **Tích hợp** để xem API key, thêm và sửa nhiều cấu hình Gemini. Nút **Kích hoạt** chọn cấu hình cho lần gọi tiếp theo. Cấu hình đã lưu từ trước hoặc key trong `.env` vẫn dùng được. Key chỉ hiển thị trên trang Tích hợp của admin, không ghi vào nhật ký.
- Admin có mục **Ảnh đã lưu** để xem và xóa ảnh theo ngày gửi Zalo. Thao tác xóa chỉ xóa dữ liệu ảnh, giữ mã OCR và số lượt QuickCode, bỏ qua ảnh đang xử lý và ghi lại sự kiện xóa trong nhật ký.
- Tài khoản thường có quyền xem ảnh gốc còn lưu từ nhật ký OCR và mở trang **Ảnh đã lưu** để tìm theo ngày. Chỉ admin có quyền xóa ảnh, sửa OCR hoặc quản trị hệ thống.
- Extension nhận diện tab **Ưu tiên/Khác** theo chữ hiển thị hoặc thuộc tính truy cập, xác nhận tab đã chọn trước khi lấy danh sách. Nút **Kiểm tra chuyển mục Zalo** chỉ đổi tab để kiểm tra, không gửi mốc hay ảnh.
- Đã sửa lỗi `setResultDay is not defined` khi Chrome đọc cấu hình trước lúc tải xong script bảng quét. Lượt đang dở giữ nguyên mốc và tiếp tục theo ID ảnh sau khi tải lại extension.
- Extension 0.7.19 chỉ mở các chức năng quét, xem kết quả và báo nhóm khi máy chủ chấp nhận mã máy quét qua `/api/nhan-anh/capabilities` và hỗ trợ nhận ảnh theo lượt. Nút **Lưu và kiểm tra kết nối** kiểm tra ngay. Extension kiểm tra lại định kỳ khi rảnh và trước mỗi lượt quét. Nút dừng vẫn dùng được khi mất kết nối.
- Quét thủ công dùng mốc `#OCR` mới làm mã lượt và đưa ảnh đã lọc vào cùng hàng đợi với quét tự động. Extension gửi ảnh về máy chủ đã lưu và báo số ảnh vào hàng đợi để theo dõi kết quả Gemini.
- Extension 0.7.20 đưa nút quét chính lên đầu, thu gọn lịch quét, nhật ký, quét thủ công và cài đặt. **Thời gian chờ tìm ảnh** lưu theo trình duyệt, mặc định 3 giây, nhận từ 0 đến 60 giây. Khi đã thấy mốc nhưng chưa thấy ảnh, tiện ích kiểm tra lại đến khi hết thời gian chờ. Thời gian tìm mốc và thời gian gọi Gemini vẫn dùng cấu hình riêng.
- Trang OCR có **Tiến độ xử lý ảnh** theo mốc `#OCR`. Trang tự cập nhật số ảnh OCR đã kiểm tra, chọn gửi và số máy chủ đã nhận. Danh sách ảnh hiển thị lúc đang chờ Gemini, lúc Gemini đang đọc, mã Gemini trả về và kết quả đối chiếu QuickCode. Tài khoản xem OCR có thể xem tiến độ. Số liệu lọc ở máy khách bắt đầu có từ bản mới; ảnh cũ vẫn hiển thị kết quả đã lưu.
- Nhật ký mã, nhật ký ảnh và danh sách ảnh theo lượt trên trang OCR lấy 20 bản ghi mỗi trang. Tìm theo mã hoặc người gửi lọc trên máy chủ theo ngày rồi phân trang kết quả.
- Nhật ký admin phân trang riêng cho ảnh đã nhận, thông báo Zalo và sự kiện. Mỗi bảng lấy 20 mục mới nhất và giữ mốc lọc khi chuyển trang.
- Extension 0.7.21 lưu nhiều nhóm nhận thông báo QuickCode theo từng máy chủ và đọc được nhóm đã cài ở bản cũ. Có thể thêm, gỡ từng nhóm hoặc tắt tất cả. Mỗi nhóm có trạng thái gửi riêng trên máy chủ. Nếu lỗi một nhóm, extension vẫn thử các nhóm còn lại trong danh sách.
- Extension 0.7.22 gom các luồng vào mục **Chế độ quét**. Mặc định mở **Tự quét theo lịch** trong tab chạy riêng. **Quét một lượt** có quét thường và đọc ngược. **Kiểm thử giữa hai mốc** dùng để xem trước và gửi thử. Tắt lịch trước khi dùng chế độ thử để tránh hai lượt cùng thao tác trên Zalo.
- Extension 0.7.23 kiểm tra lại ô soạn sau khi Zalo chèn thẻ @All, đặt con trỏ sau thẻ và thử dán phần `ngưng …` nếu lệnh gõ không chèn được. Khi chưa bấm gửi, có thể dọn bản nháp mà extension vừa tạo nếu nội dung vẫn khớp. Kết quả gửi hoặc lỗi hiện ngay trong mục cấu hình báo nhóm.
- Extension 0.7.24 đánh thức tab quét theo từng lượt bằng Chrome Alarms và hiển thị giờ lượt tiếp theo ngay trong bảng. Nếu Zalo đang bận khi đến lịch, máy quét thử lại ở lần hẹn sau. Khi lịch bật, các lần gửi báo nhóm chạy trong lượt quét để tránh tranh quyền thao tác với tab quét.
- Extension 0.7.25 cho chỉnh thời gian tìm mốc `#OCR` từ 1–120 giây, mặc định 25 giây, lưu theo trình duyệt. Thời gian này áp dụng khi quét tự động, quét một lượt và dùng nút tự tìm hai mốc. Hai nút bật/tắt lịch nằm chung với giờ lượt tiếp theo.
- Extension 0.7.26 dùng chung khóa thao tác Zalo cho lịch quét, quét một lượt, kiểm thử thủ công và gửi báo nhóm. Lượt báo nhóm chạy độc lập chỉ tiếp tục khi trạng thái lưu xác nhận lịch quét đã tắt. Các lần bật/tắt lịch đến trong lúc tab quét đang khởi tạo được kiểm tra lại sau khi thao tác hiện tại hoàn tất.
- Backend ghi nhận chu kỳ báo mới ngay khi một mục QuickCode đang đầy được chỉnh về dưới hạn mức. OCR có thể cộng đầy lại ngay sau đó, kể cả khi extension chưa kịp kiểm tra lúc còn thiếu lượt. Quét lại có chủ đích bằng cách thu hồi mốc vẫn dùng quy tắc tính theo lượt quét hiện có.
- Admin chọn ngày, tuần (thứ Hai đến Chủ nhật) hoặc tháng theo ngày gửi trên Zalo ở **Ảnh đã lưu → Xóa dữ liệu**. Có thể chỉ xóa tệp hoặc xóa cả bản ghi OCR và dữ liệu xử lý liên quan. Hệ thống giữ số lượt QuickCode, bỏ qua ảnh đang xử lý và ghi thao tác xóa vào nhật ký admin.
- Extension 0.7.28 giữ chat mới xuất hiện cạnh một dòng ghim cũ sau khi cuộn. Khi tự dò mốc, nếu mốc cũ được gửi nhiều lần, extension dùng tin mốc gần nhất phía trên mốc kết thúc. Bảng extension ở chế độ tự quét hiện nhật ký và lỗi từ tab chạy lịch, gồm các chat đã chọn và các nhóm bị lọc.
- Ảnh qua bộ lọc OCR được Gemini đọc toàn ảnh để trả mã ứng viên. Hàng đợi quét thường so khớp chính xác trước, rồi dùng so khớp mềm nếu chưa khớp. **Đọc ngược → Khớp chính xác** chỉ xét khớp đúng. Trang tiến độ giữ mã Gemini trả về và hiển thị riêng kết quả đối chiếu QuickCode.
- Trang **Tích hợp** dùng nút **Bật/Tắt** riêng cho từng cấu hình Gemini hoặc GPT. Server gửi ảnh tới mọi cấu hình đang bật. Cấu hình mới mặc định tắt. Cấu hình chính và các cấu hình bật song song từ bản cũ được chuyển thành đang bật. Máy chủ gộp mã đã xác nhận và cộng một lần cho mỗi mục QuickCode trên một ảnh. **Caution** lưu ứng viên theo từng cấu hình, các mã khác nhau, so khớp mềm, lỗi và kết quả không rõ.

- Extension 0.7.30 dùng kết quả Tesseract sau khi lọc ảnh để lấy thêm mã ứng viên. Server đối chiếu OCR máy khách cùng Gemini và GPT, cả khi đọc ngược. Quét thường và đọc ngược mềm thử khớp chính xác trước rồi khớp gần đúng. Caution hiển thị nguồn OCR nếu ảnh cần xem lại. Mỗi mục QuickCode chỉ được cộng một lần cho cùng ảnh trong lượt.

- Admin mở **Nhật ký** và lọc theo mốc để xem ứng viên, lỗi và kết quả đối chiếu của từng cấu hình Gemini/GPT và OCR máy khách. Extension 0.7.31 gửi thêm vị trí và ID ảnh đã phát hiện nhưng bị bộ lọc loại, lỗi tải/đọc OCR hoặc chưa được server xác nhận. Nhật ký tiến độ ghi số ảnh đã phát hiện, đã lọc, đã chọn và đã nhận.
- Trang **Tra mã OCR** có mục **Caution** theo ngày với các bộ lọc lỗi, chưa chắc chắn, không khớp và không đọc ra mã. Thành viên có thể mở ảnh, thêm ảnh, sửa mã và thử đồng bộ trên trang OCR như admin.

- Nhật ký admin lưu tối đa 4.000 ký tự đầu ra mỗi nguồn để so sánh với mã ứng viên. Extension 0.7.32 lưu văn bản Tesseract cho ảnh đã gửi và ảnh bị bộ lọc loại. Server ghi nội dung trả về của Gemini/GPT từ lần gọi có sẵn, kể cả nội dung sai định dạng nếu API có trả về văn bản.

- Extension 0.7.33 giữ ảnh đã qua OCR nhưng gửi lỗi trong bộ nhớ của Chrome và gửi lại vào đầu lượt sau theo đúng mốc gốc. Ảnh được xóa khỏi hàng đợi khi server xác nhận nhận. Nhật ký admin hiện trạng thái ảnh chờ gửi lại.

- Extension 0.7.34 nhận mã gồm 3 chữ cái khi đứng riêng hoặc cạnh nhãn giới thiệu. Server hỗ trợ đối chiếu chính xác các mã đó, kể cả khi mã đứng cuối tên mục QuickCode như `Bắc_á ZFM`.
- Extension 0.7.35 và server nhận mã có chữ từ 2 ký tự và mã chỉ gồm số từ 3 chữ số. Mã ngắn chỉ cộng khi khớp chính xác.
- Extension 0.7.36 hỗ trợ đối chiếu trường **Chi nhánh quản lý** khi có mục QuickCode điền tên chi nhánh. Server khớp toàn bộ chuỗi đã bỏ dấu, chuẩn hóa chữ hoa và khoảng trắng. Lượt chỉ có chi nhánh yêu cầu ô mã giới thiệu được xác nhận trống. Nếu nhiều mục trùng hoặc mã và chi nhánh khớp hai mục khác nhau, trang **Caution** ghi lý do và ảnh chờ xem.
- Extension 0.7.37 quét lại chat khi mốc đang chờ chưa gửi mà Zalo đã có tin mới, rồi gửi mốc dựa trên phạm vi mới. Trạng thái tự quét hiện lỗi của chat nếu lượt chưa hoàn tất.

- Thành viên đã đăng nhập có thể mở **Tài khoản** để xem địa chỉ máy chủ và sao chép mã kết nối extension. Quyền quản lý tài khoản và cấu hình Gemini/GPT vẫn nằm trong trang admin.

## Chạy thử

1. Trong `ocr_tool/zalo_web_extension`, chạy `npm ci` và `npm run build`. Nạp lại thư mục extension đã build trong Chrome. Tesseract, WebAssembly và dữ liệu ngôn ngữ đi kèm extension.
2. Từ `ocr_tool`, dùng Python đã cài `requirements.txt` để chạy `python scan_server.py create-admin admin` và đặt mật khẩu admin. Đặt `GEMINI_API_KEY` trong `ocr_tool/.env` rồi chạy `python scan_server.py`. Dịch vụ mặc định ở `http://127.0.0.1:8765` và dùng QuickCode của máy đó. Khi dùng máy chủ chung, đặt `SCAN_SERVER_ORIGIN` thành URL HTTPS của reverse proxy trỏ tới cổng nội bộ 8765. Chạy một tiến trình backend.
3. Đăng nhập admin ở `/dang-nhap`. Vào **Tài khoản** để cấp tài khoản tra cứu và lấy **Mã kết nối extension quét ảnh**. Lưu địa chỉ máy chủ cùng mã đó trong mục **Máy chủ lọc ảnh và Gemini** của extension. Chọn mục **Ưu tiên** hoặc **Khác**, số chat và số phút giữa các lượt. Chat cần có một mốc `#OCR-…` đầu tiên do tài khoản Zalo đang dùng gửi. Bấm **Bật tự quét** một lần, giữ Chrome và Zalo Web đăng nhập. Có thể tắt bằng **Tắt tự quét**.
4. QuickCode mở ở trang chủ máy chủ. Admin hoặc extension có mã kết nối xem được trạng thái từng ảnh qua `GET /api/scan-batches/<mốc URL-encode>`. Trạng thái gồm `queued`, `syncing`, `counted`, `no_code`, `unmatched`, `needs_review` và `failed`.
5. Để bật thông báo đầy, mở nhóm Zalo muốn nhận tin. Trong mục **Báo nhóm Zalo khi QuickCode đủ lượt**, bấm **Dùng nhóm đang mở** rồi **Bật thông báo**. Extension kiểm tra sau lượt quét và định kỳ khi panel hoặc tab tự quét còn mở.
