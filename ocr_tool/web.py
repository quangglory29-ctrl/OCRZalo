"""Chạy giao diện web cục bộ: python web.py"""
from flask import Flask, jsonify, render_template, request
from PIL import UnidentifiedImageError, Image
import pytesseract
from ocr import read_image_details
from zalo_web_intake import intake

app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=16 * 1024 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost"],
                  INTAKE_ORIGIN="http://127.0.0.1:5000", INTAKE_HOME="/", INTAKE_EXTENSION_UPLOAD=True)
app.register_blueprint(intake)


@app.get('/')
def index():
    return render_template('index.html')


@app.post('/api/ocr')
def recognize():
    upload = request.files.get('image')
    language = request.form.get('lang', 'vie+eng')
    mode = request.form.get('mode', 'enhanced')
    if upload is None or not upload.filename:
        return jsonify(error='Bạn chưa chọn ảnh.'), 400
    if language not in {'vie', 'eng', 'vie+eng'}:
        return jsonify(error='Ngôn ngữ không hợp lệ.'), 400
    if mode not in {'enhanced', 'fast'}:
        return jsonify(error='Chế độ không hợp lệ.'), 400
    try:
        # Đọc trực tiếp từ bộ nhớ, không lưu ảnh upload vào thư mục dự án.
        result = read_image_details(upload.stream, language, mode,
                                    auto_crop=request.form.get('auto_crop', 'true') == 'true')
        return jsonify(result)
    except (UnidentifiedImageError, Image.DecompressionBombError):
        return jsonify(error='File không phải ảnh hợp lệ hoặc ảnh quá lớn.'), 400
    except (OSError, RuntimeError, UnicodeError, pytesseract.TesseractError):
        app.logger.exception('OCR failed')
        return jsonify(error='Không đọc được ảnh. Kiểm tra ảnh và cài đặt Tesseract.'), 422


@app.errorhandler(413)
def too_large(error):
    return jsonify(error='Ảnh quá lớn. Hãy chọn ảnh nhỏ hơn 15 MB.'), 413


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=False)
