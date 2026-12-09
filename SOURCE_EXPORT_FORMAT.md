# Format Ekspor Sumber untuk Rekonsiliasi

File-file ini harus berasal dari eksekusi/periode yang sama dengan laporan. Simpan secara lokal dan jangan unggah token, password, nama/email/nomor telepon/alamat pelanggan, atau informasi pribadi lain.

## 1. Report CSV

Ekspor tab laporan setelah menjalankan Parent kandidat. CSV harus memiliki satu baris `EXECUTION_SUMMARY` lalu baris `PRODUCT`.

## 2. Inventory JSON

Array seluruh response page dari GET `/inventory/`, tetap dalam urutan page:

```json
[
  {
    "data": [
      {
        "item_id": "SKU-001",
        "item_code": "SKU-001",
        "item_name": "Nama produk induk",
        "item_group_id": null,
        "total_stocks": { "available": 12 }
      }
    ]
  },
  {
    "data": []
  }
]
```

Sertakan semua halaman, termasuk page terakhir kosong bila API memerlukan request konfirmasi akhir setelah jumlah item tepat kelipatan page size. Jika `total_stocks.available` tidak tersedia, sertakan seluruh `location_stocks[].available` untuk semua gudang.

## 3. Sales Orders JSON

Wajib bungkus halaman dengan metadata request agar periode yang direkonsiliasi dapat dicocokkan tepat dengan timestamp frozen dari laporan:

```json
{
  "request": {
    "transaction_date_from": "2026-11-09T12:03:28.000+07:00",
    "transaction_date_to": "2026-12-09T12:03:28.000+07:00"
  },
  "pages": [
    {
      "data": [
        {
          "salesorder_id": "ORDER-001",
          "internal_status": "SHIPPED"
        },
        {
          "salesorder_id": "ORDER-002",
          "internal_status": "PENDING"
        }
      ],
      "totalCount": 2
    }
  ]
}
```

Ganti timestamp contoh dengan `period_start_iso` dan `period_end_iso` dari `EXECUTION_SUMMARY`. Sertakan setiap page dan nilai `totalCount` yang dikembalikan API.

## 4. Sales Order Details JSON

Array detail untuk setiap order yang statusnya SHIPPED pada daftar order tersebut. Tidak boleh ada detail yang hilang atau detail dari order non-SHIPPED.

```json
[
  {
    "salesorder_id": "ORDER-001",
    "items": [
      {
        "item_id": "SKU-001",
        "item_group_id": "GROUP-001",
        "qty_in_base": 2,
        "qty": 2
      }
    ]
  }
]
```

Sertakan hanya field yang diperlukan untuk perhitungan. Jangan sertakan nama pembeli, alamat, nomor telepon, email, catatan pelanggan, token, atau header Authorization.

## 5. Jalankan pemeriksaan

Letakkan keempat file di folder yang sama dengan kedua script validator, lalu jalankan:

```bash
python scripts/validate_report_csv.py Velocity_Report.csv

python scripts/reconcile_report_sources.py \
  --report Velocity_Report.csv \
  --inventory inventory-pages.json \
  --orders sales-orders.json \
  --details shipped-order-details.json
```

`INTERNAL_CSV_VALIDATION=PASS` hanya membuktikan konsistensi internal CSV. `SOURCE_RECONCILIATION=PASS` berarti nilai laporan telah dihitung ulang dan cocok dengan ekspor API sumber yang disediakan. Simpan output terminal sebagai bukti audit.
