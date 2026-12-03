# Demo sederhana

Masuk memakai akun karyawan, pilih **Atlas Operations**, lalu buat percakapan baru.

Kirim pertanyaan:

> Apakah bukti pengeluaran wajib dilampirkan?

Jawaban yang ditunjukkan oleh sumber kebijakan:

> Bukti pengeluaran wajib dilampirkan.

Buka **Sumber S1** untuk memperlihatkan kebijakannya.

Dataset awal berisi satu perusahaan, satu kebijakan reimbursement, dan satu
perjalanan kantor. Percakapan, draft dan pengajuan masih kosong.

Untuk mengulang dari awal, buka `Reset-Demo.cmd` atau jalankan
`python deployment/demo/reset.py` dari folder repo. Setelah selesai, masuk lagi
dan gunakan pertanyaan yang sama. Reset juga mengembalikan kondisi awal apabila
pengajuan sudah diproses sampai approval.
